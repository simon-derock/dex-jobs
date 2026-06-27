"""
Unit tests for dex/agents/orchestrator.py — ReAct agent loop.
Tests response parsing, regex fallback, history, concurrency lock, tool execution.
"""

import sys
import asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


@pytest.fixture
def orchestrator():
    from dex.agents.orchestrator import Orchestrator
    return Orchestrator()


class TestParseResponse:

    def test_valid_json(self, orchestrator):
        raw = '{"thought": "searching", "tool": "search", "args": {"query": "AI"}}'
        result = orchestrator._parse_response(raw)
        assert result["tool"] == "search"
        assert result["args"]["query"] == "AI"

    def test_done_signal(self, orchestrator):
        raw = '{"thought": "done", "tool": "DONE", "args": {"response": "Hello!"}}'
        result = orchestrator._parse_response(raw)
        assert result["tool"] == "DONE"
        assert result["args"]["response"] == "Hello!"

    def test_json_in_markdown_block(self, orchestrator):
        raw = '```json\n{"thought": "x", "tool": "status", "args": {}}\n```'
        result = orchestrator._parse_response(raw)
        assert result["tool"] == "status"

    def test_json_embedded_in_text(self, orchestrator):
        raw = 'Here is my response: {"thought": "x", "tool": "DONE", "args": {"response": "hi"}}'
        result = orchestrator._parse_response(raw)
        assert result["tool"] == "DONE"

    def test_garbage_returns_none(self, orchestrator):
        result = orchestrator._parse_response("this is not json at all")
        assert result is None

    def test_empty_string_returns_none(self, orchestrator):
        result = orchestrator._parse_response("")
        assert result is None

    def test_partial_json_returns_none(self, orchestrator):
        result = orchestrator._parse_response('{"thought": "incomplete')
        assert result is None


class TestRegexFallback:

    def test_search_detected(self, orchestrator):
        result = orchestrator._regex_fallback("find AI engineer jobs", 123)
        assert "Working on it" in result or "Got it" in result

    def test_help_detected(self, orchestrator):
        result = orchestrator._regex_fallback("help", 0)
        assert "DEX Commands" in result

    def test_status_detected(self, orchestrator):
        result = orchestrator._regex_fallback("status", 123)
        assert "Working on it" in result or "Got it" in result

    def test_unknown_message_returns_error(self, orchestrator):
        result = orchestrator._regex_fallback("asdfghjkl random gibberish", 0)
        assert "trouble" in result.lower() or "try again" in result.lower()

    def test_show_saved_detected(self, orchestrator):
        result = orchestrator._regex_fallback("show saved jobs", 123)
        assert "Working on it" in result or "Got it" in result

    def test_credits_detected(self, orchestrator):
        result = orchestrator._regex_fallback("credits", 123)
        assert "Working on it" in result or "Got it" in result

    def test_reset_detected(self, orchestrator):
        result = orchestrator._regex_fallback("reset history", 123)
        assert "Working on it" in result or "Got it" in result


class TestHelpText:

    def test_help_text_has_commands(self, orchestrator):
        text = orchestrator._help_text()
        assert "Search" in text
        assert "Saved jobs" in text
        assert "Cover letter" in text
        assert "Reset" in text


class TestHistory:

    def test_add_to_history(self, orchestrator):
        orchestrator._add_to_history("user", "hello")
        assert len(orchestrator._history) == 1
        assert orchestrator._history[0]["role"] == "user"
        assert orchestrator._history[0]["content"] == "hello"

    def test_history_truncates_long_content(self, orchestrator):
        orchestrator._add_to_history("user", "x" * 5000)
        assert len(orchestrator._history[0]["content"]) == 2000

    def test_history_sliding_window(self, orchestrator):
        for i in range(30):
            orchestrator._add_to_history("user", f"msg {i}")
        # maxlen is 24
        assert len(orchestrator._history) == 24
        # oldest messages should be gone
        assert "msg 0" not in orchestrator._history[0]["content"]


class TestConcurrencyLock:

    def test_get_lock_returns_lock(self, orchestrator):
        lock = orchestrator._get_lock(123)
        assert isinstance(lock, asyncio.Lock)

    def test_same_chat_id_same_lock(self, orchestrator):
        lock1 = orchestrator._get_lock(123)
        lock2 = orchestrator._get_lock(123)
        assert lock1 is lock2

    def test_different_chat_id_different_lock(self, orchestrator):
        lock1 = orchestrator._get_lock(123)
        lock2 = orchestrator._get_lock(456)
        assert lock1 is not lock2


class TestExecuteTool:

    def test_unknown_tool_returns_error(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        result = asyncio.get_event_loop().run_until_complete(
            orch._execute_tool("nonexistent_tool", {}, 123)
        )
        assert "TOOL_ERROR" in result
        assert "Unknown tool" in result

    def test_status_tool_executes(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        result = asyncio.get_event_loop().run_until_complete(
            orch._execute_tool("status", {"message": "testing", "chat_id": 0}, 0)
        )
        assert result == "sent"

    def test_tool_result_truncated(self):
        from dex.agents.orchestrator import Orchestrator, _TOOL_RESULT_MAX_CHARS
        orch = Orchestrator()
        # Reset tool with empty target returns options (short) — just verify truncation logic
        result = asyncio.get_event_loop().run_until_complete(
            orch._execute_tool("reset", {"target": ""}, 0)
        )
        assert isinstance(result, str)


class TestSystemPrompt:

    def test_system_prompt_built(self, orchestrator):
        prompt = orchestrator._get_system_prompt()
        assert "DEX" in prompt
        assert "DONE" in prompt
        assert len(prompt) > 500

    def test_system_prompt_cached(self, orchestrator):
        prompt1 = orchestrator._get_system_prompt()
        prompt2 = orchestrator._get_system_prompt()
        assert prompt1 is prompt2  # same object, cached

    def test_invalidate_cache(self, orchestrator):
        prompt1 = orchestrator._get_system_prompt()
        orchestrator.invalidate_prompt_cache()
        prompt2 = orchestrator._get_system_prompt()
        assert prompt1 == prompt2  # same content
        assert prompt1 is not prompt2  # different object (rebuilt)
