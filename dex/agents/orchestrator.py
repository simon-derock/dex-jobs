"""
Orchestrator — DEX's ReAct agent brain.

Single agent loop: Think -> Act -> Observe -> Decide.
LLM picks which tool to call. No hardcoded intent handlers.
Falls back to regex if ALL LLM providers fail.
"""

import asyncio
import json
import re
from collections import deque
from typing import Any

from dex.agents.base import Agent
from dex.agents.tools import build_registry, ToolRegistry
from dex.agents.prompts import build_system_prompt
from dex.utils.logger import get_logger, Timer

log = get_logger("orchestrator")

_MAX_STEPS = 12
_MAX_CONTEXT_MESSAGES = 24
_TOOL_RESULT_MAX_CHARS = 3000


class Orchestrator(Agent):
    name = "orchestrator"
    default_route = "intent_parse"
    default_prompt = "You are DEX, an AI job hunting agent."

    def __init__(self):
        super().__init__()
        self._agents: dict[str, Agent] = {}
        self._registry: ToolRegistry = build_registry()
        self._history: deque[dict] = deque(maxlen=_MAX_CONTEXT_MESSAGES)
        self._memory = None
        self._last_result: str = ""
        self._user_locks: dict[int, asyncio.Lock] = {}
        self._meta_addendum: str = ""
        self._system_prompt_cache: str = ""
        self._bg_tasks: set = set()

    def _get_memory(self):
        if self._memory is None:
            try:
                from dex.memory import get_memory_manager
                self._memory = get_memory_manager()
            except Exception:
                pass
        return self._memory

    def register_agent(self, agent: Agent):
        self._agents[agent.name] = agent
        log.info("agent_registered", agent=agent.name)

    def get_agent(self, name: str) -> Agent | None:
        return self._agents.get(name)

    def _get_lock(self, chat_id: int) -> asyncio.Lock:
        """Per-user lock — prevents two agent loops running simultaneously."""
        if chat_id not in self._user_locks:
            self._user_locks[chat_id] = asyncio.Lock()
        return self._user_locks[chat_id]

    def _get_system_prompt(self) -> str:
        """Build or return cached system prompt with tool schemas."""
        if not self._system_prompt_cache:
            schemas = self._registry.get_schemas()
            self._system_prompt_cache = build_system_prompt(
                schemas, resume_summary=""
            )
            if self._meta_addendum:
                self._system_prompt_cache += f"\n\n{self._meta_addendum}"
        return self._system_prompt_cache

    def invalidate_prompt_cache(self):
        """Force rebuild on next call (e.g. after meta-prompt runs)."""
        self._system_prompt_cache = ""

    async def warm_up(self):
        """One-time startup: run meta-prompt to personalize system prompt."""
        try:
            from dex.agents.prompts import build_meta_prompt
            from dex.agents.tools import tool_get_resume
            resume = await tool_get_resume()
            if resume and "No resume" not in resume:
                meta_prompt = build_meta_prompt(resume)
                addendum = await self.think(
                    meta_prompt, route="intent_parse",
                    max_tokens=200, temperature=0.2,
                )
                self._meta_addendum = addendum.strip()
                self.invalidate_prompt_cache()
                log.info("meta_prompt_done", addendum_len=len(self._meta_addendum))
        except Exception as e:
            log.warning("meta_prompt_failed", error=str(e)[:200])

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    async def route(self, text: str, chat_id: int | None = None) -> str:
        """Main entry: run the ReAct agent loop for this message."""
        chat_id = chat_id or 0

        # Quick delivery commands — no agent loop needed
        lower = text.strip().lower()
        if lower in ("stop", "cancel", "stop sending", "stop delivery"):
            from dex.bot.delivery import stop_delivery
            stopped = stop_delivery(chat_id)
            return "Delivery stopped. Remaining jobs stay in queue." if stopped else "No delivery running."
        if lower in ("send pending", "send more", "deliver", "resume delivery"):
            from dex.bot.delivery import start_delivery, get_queue_count
            count = await get_queue_count()
            if count == 0:
                return "No pending jobs in queue. Search for jobs first."
            started = start_delivery(chat_id)
            return f"Delivering {count} pending jobs..." if started else "Delivery already running."

        lock = self._get_lock(chat_id)

        if lock.locked():
            return "I'm still working on your last request. Please wait."

        async with lock:
            return await self._run_agent_loop(text, chat_id)

    async def _run_agent_loop(self, text: str, chat_id: int) -> str:
        """ReAct loop: Think -> Act -> Observe, up to _MAX_STEPS."""
        self._add_to_history("user", text)

        # Build conversation context for LLM
        system_prompt = self._get_system_prompt()
        messages = [{"role": "system", "content": system_prompt}]

        # Sliding window of recent history (excluding current message, already appended)
        history_window = list(self._history)[:-1][-(_MAX_CONTEXT_MESSAGES - 2):]
        messages.extend(history_window)
        messages.append({"role": "user", "content": text})

        loop_start = __import__("time").monotonic()
        # Track (tool, args_signature) — only same tool + same args is a loop.
        # Different queries for multi-round search are NOT a loop.
        call_signatures: dict[str, int] = {}
        accumulated_search_results: list[str] = []  # collect search rounds for DONE injection
        search_completed = False  # guard: prevent multi-round overshoot

        for step in range(_MAX_STEPS):
            with Timer() as step_t:
                try:
                    raw = await self._llm_call(messages)
                except RuntimeError:
                    # ALL LLM providers failed — regex emergency
                    log.error("all_llm_failed_regex_fallback")
                    return self._regex_fallback(text, chat_id)

            parsed = self._parse_response(raw)
            if parsed is None:
                if not raw.strip():
                    # Empty response from LLM (provider timeout/flake) — skip this step and retry
                    log.warning("empty_llm_response_retrying", step=step)
                    continue
                # Non-empty but unparseable (e.g. JSON truncated at max_tokens).
                # If we have accumulated search results, deliver those — don't lose them.
                log.warning("unparseable_response", raw=raw[:200])
                if accumulated_search_results:
                    log.info("unparseable_rescued_by_accumulated_results")
                    result = "\n\n---\n\n".join(accumulated_search_results)
                    self._add_to_history("assistant", result)
                    return result
                self._add_to_history("assistant", raw)
                return raw

            thought = parsed.get("thought", "")
            tool_name = parsed.get("tool", "")
            args = parsed.get("args", {})

            log.info("agent_step", step=step, tool=tool_name,
                     thought=thought[:80], latency_ms=step_t.latency_ms)

            # DONE signal — return response to user
            if tool_name == "DONE":
                response = args.get("response", "")
                # Guard: if LLM calls DONE but never ran search, and text has search intent,
                # force a search instead of accepting hallucinated results.
                _SEARCH_WORDS = re.compile(
                    r'\b(find|search|hunt|get me|show me|look for|fetch)\b.*\bjobs?\b'
                    r'|\bjobs?\b.*\b(find|search|hunt)\b', re.IGNORECASE
                )
                if (not search_completed
                        and not accumulated_search_results
                        and _SEARCH_WORDS.search(text)
                        and step < _MAX_STEPS - 2):
                    log.warning("done_without_search_intercepted", step=step, response=response[:100])
                    messages.append({"role": "assistant", "content": raw})
                    messages.append({
                        "role": "user",
                        "content": (
                            "[SYSTEM] You called DONE but never ran the `search` tool. "
                            "The `status` tool only sends a Telegram notification — it does NOT scrape jobs. "
                            "You MUST call `search` now to actually find the jobs the user requested."
                        )
                    })
                    continue
                # Always prefer full accumulated search results over the agent's DONE summary.
                # The agent only sees truncated results; accumulated_search_results holds the full cards.
                if accumulated_search_results:
                    response = "\n\n---\n\n".join(accumulated_search_results)
                self._last_result = response
                self._add_to_history("assistant", response)
                total_ms = round((__import__("time").monotonic() - loop_start) * 1000, 1)
                log.info("agent_done", steps=step + 1, total_latency_ms=total_ms)
                return response

            # Loop guard: same tool + same args called twice = true loop, abort.
            # Multi-round search (same tool, different query args) is NOT a loop.
            sig = f"{tool_name}:{json.dumps(args, sort_keys=True, default=str)}"
            call_signatures[sig] = call_signatures.get(sig, 0) + 1
            if call_signatures[sig] > 1:
                log.warning("tool_loop_detected", tool=tool_name, sig=sig[:120])
                messages.append({"role": "assistant", "content": raw})
                messages.append({
                    "role": "user",
                    "content": f"[SYSTEM] You already called '{tool_name}' with these exact same arguments. Do not repeat. Call DONE with what you have or try a different tool/query."
                })
                continue

            # Execute tool — get full result before truncation for accumulation
            result_full = await self._execute_tool(tool_name, args, chat_id, truncate=False)

            # Accumulate FULL search results so DONE delivers all job cards
            if tool_name == "search" and result_full and "TOOL_ERROR" not in result_full:
                accumulated_search_results.append(result_full)
                search_completed = True

            # Truncate for LLM context (LLM only needs "Showing: N" header, not all cards)
            if isinstance(result_full, str) and len(result_full) > _TOOL_RESULT_MAX_CHARS:
                result_for_llm = result_full[:_TOOL_RESULT_MAX_CHARS] + f"\n... (truncated, {len(result_full)} chars total)"
            else:
                result_for_llm = result_full

            # Append assistant action + tool result to messages
            messages.append({"role": "assistant", "content": raw})
            messages.append({
                "role": "user",
                "content": f"[TOOL RESULT: {tool_name}]\n{result_for_llm}"
            })

            # Search-done guard: after first successful search, nudge LLM to wrap up
            if search_completed and tool_name == "search":
                messages.append({
                    "role": "user",
                    "content": (
                        "[SYSTEM] Search complete. Jobs are queued for delivery (extras held separately). "
                        "Do NOT search again — call DONE with a short summary. "
                        "The delivery system handles sending jobs automatically."
                    )
                })

        # Exhausted steps — return accumulated search results if any, else last known result
        total_ms = round((__import__("time").monotonic() - loop_start) * 1000, 1)
        log.warning("agent_max_steps", steps=_MAX_STEPS, total_latency_ms=total_ms)
        if accumulated_search_results:
            return "\n\n---\n\n".join(accumulated_search_results)
        return self._last_result or "I ran out of steps. Please try a simpler request."

    async def _llm_call(self, messages: list[dict]) -> str:
        """Single LLM call with the full message context."""
        from dex.llm import router as llm
        response = await llm.call(
            route="intent_parse",
            messages=messages,
            max_tokens=2048,
            temperature=0.1,
            json_mode=True,
        )
        return response.text

    def _parse_response(self, raw: str) -> dict | None:
        """Parse LLM JSON response. Returns None if unparseable."""
        raw = raw.strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
        # Strip markdown code fences and retry
        if "```" in raw:
            stripped = re.sub(r"```(?:json)?", "", raw).replace("```", "").strip()
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                pass
        # Find the outermost balanced { ... } block
        start = raw.find("{")
        if start != -1:
            depth = 0
            for i, ch in enumerate(raw[start:], start):
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(raw[start:i + 1])
                        except json.JSONDecodeError:
                            break
        return None

    async def _execute_tool(self, tool_name: str, args: dict, chat_id: int, truncate: bool = True) -> str:
        """Execute a tool by name, auto-injecting chat_id where needed."""
        # Normalize tool name — LLM might output "Search" or " search "
        clean_name = tool_name.strip()
        tool = self._registry.get(clean_name) or self._registry.get(clean_name.lower())
        if tool is None:
            return f"TOOL_ERROR: Unknown tool '{tool_name}'. Available: {', '.join(self._registry.tool_names())}"

        # Always force chat_id — never let the LLM override with a hallucinated value
        if "chat_id" in (tool.parameters or {}):
            args["chat_id"] = chat_id

        # Clean args — only pass params the tool accepts, cast int params
        valid_params = set(tool.parameters.keys()) if tool.parameters else set()
        clean_args = {}
        for k, v in args.items():
            if valid_params and k not in valid_params:
                continue
            # Cast string numbers to int for int-typed params
            param_desc = (tool.parameters or {}).get(k, "")
            if isinstance(param_desc, str) and param_desc.startswith("int") and isinstance(v, str):
                try:
                    v = int(v)
                except (ValueError, TypeError):
                    pass
            clean_args[k] = v

        try:
            with Timer() as t:
                result = await tool.fn(**clean_args)
            log.info("tool_executed", tool=tool_name, latency_ms=t.latency_ms,
                     result_len=len(result) if isinstance(result, str) else 0)
        except TypeError as e:
            # Wrong args — tell the LLM what happened
            return f"TOOL_ERROR: Bad arguments for {tool_name}: {e}"
        except Exception as e:
            return f"TOOL_ERROR: {type(e).__name__}: {str(e)[:200]}"

        # Truncate massive results to fit context window (caller can opt out)
        if truncate and isinstance(result, str) and len(result) > _TOOL_RESULT_MAX_CHARS:
            result = result[:_TOOL_RESULT_MAX_CHARS] + f"\n... (truncated, {len(result)} chars total)"

        return result

    # ------------------------------------------------------------------
    # Regex emergency fallback — only if ALL LLM providers are down
    # ------------------------------------------------------------------

    _REGEX_PATTERNS: list[tuple[str, str, dict]] = [
        (r"\b(search|find|hunt|look for)\b", "search", {}),
        (r"\b(show saved|send saved|get saved|saved jobs|last \d+|show last|get last)\b", "get_db", {}),
        (r"\b(status|health|ping)\b", "get_health", {}),
        (r"\b(credits?|usage|vault)\b", "get_credits", {}),
        (r"\b(help|commands)\b", "_help", {}),
        (r"\breset\b", "reset", {}),
    ]

    def _regex_fallback(self, text: str, chat_id: int) -> str:
        """Synchronous regex fallback. Returns a coroutine-wrapped result."""
        lower = text.lower().strip()

        for pattern, tool_name, extra_args in self._REGEX_PATTERNS:
            if re.search(pattern, lower):
                if tool_name == "_help":
                    return self._help_text()
                # Can't await here since this is sync fallback —
                # schedule and return a placeholder
                tool = self._registry.get(tool_name)
                if tool:
                    # For search, extract a basic query
                    args = dict(extra_args)
                    if tool_name == "search":
                        query = re.sub(r"\b(search|find|hunt|look for)\b", "", lower).strip()
                        args["query"] = query or "software engineer"
                        args["chat_id"] = chat_id
                    elif tool_name == "get_db":
                        # Extract limit
                        m = re.search(r"(\d+)", lower)
                        args["limit"] = int(m.group(1)) if m else 25
                    elif tool_name == "reset":
                        args["target"] = lower.replace("reset", "").strip() or "all"

                    # Fire-and-forget async execution, return status message
                    try:
                        task = asyncio.create_task(self._fallback_exec(tool, args, chat_id))
                        self._bg_tasks.add(task)
                        task.add_done_callback(self._bg_tasks.discard)
                    except RuntimeError:
                        pass  # No running event loop (e.g. in tests)
                    return "Got it. Working on it now (LLM is down, using fallback mode)."

        return "I'm having trouble with my AI providers right now. Please try again in a minute."

    async def _fallback_exec(self, tool, args: dict, chat_id: int):
        """Execute tool in background and send result to chat."""
        try:
            result = await tool.fn(**args)
            if result and chat_id:
                from dex.bot.main import send_to_chat
                await send_to_chat(chat_id, result)
        except Exception as e:
            log.warning("fallback_exec_failed", error=str(e)[:200])

    @staticmethod
    def _help_text() -> str:
        return (
            "*DEX Commands*\n\n"
            "Search: find/search/hunt <query>\n"
            "Saved jobs: show saved / last 100 jobs\n"
            "Job details: show job #<id>\n"
            "Mark applied: applied to #<id>\n"
            "Cover letter: cover letter for #<id>\n"
            "Reports: daily/weekly/monthly report\n"
            "Interview: interview me for #<id>\n"
            "Outreach: outreach for #<id>\n"
            "Salary: salary check <role>\n"
            "Config: set <key> to <value>\n"
            "Credits: credits / vault / usage\n"
            "Add key: add <service> key: <key>\n"
            "Reset: reset config/keys/jobs/all\n"
            "Export: export xlsx\n"
            "Optimize: optimize\n"
            "Status: status / health"
        )

    # ------------------------------------------------------------------
    # History management
    # ------------------------------------------------------------------

    def _add_to_history(self, role: str, content: str):
        """Add to sliding window conversation history."""
        self._history.append({
            "role": role,
            "content": (content or "")[:2000],
        })
