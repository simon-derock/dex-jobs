"""
Three-tier memory manager for DEX.

TIER 1 — CONSCIOUSNESS: ~500-token Supabase doc, always in context.
          Rewrites every 10 exchanges via LLM (fire-and-forget).

TIER 2 — SEMANTIC MEMORY: facts in Qdrant `memory` collection.
          Top-5 retrieved per query. Extracted from each exchange async.

TIER 3 — CHAT HISTORY: every message in Supabase `chat_history`.
          Last 6 always included in context.

All LLM extraction / rewrite tasks are fire-and-forget — never block response.
Context cost: ~4K tokens, constant regardless of history length.
"""

import asyncio
import json
import re
from datetime import datetime, timezone

from dex.utils.logger import get_logger

log = get_logger("memory")

def _mem_cfg(key: str, default):
    try:
        from dex.storage.config_engine import get_config
        return get_config(f"memory:{key}", default)
    except Exception:
        return default


class MemoryManager:
    def __init__(self):
        self._exchange_count = 0
        self._consciousness_cache: str = ""
        self._loaded = False
        self._bg_tasks: set = set()

    async def retrieve(self, query: str) -> dict:
        """
        Fetch all three tiers concurrently. Returns context dict:
          {consciousness: str, history: list[dict], facts: list[str]}
        """
        history_window = _mem_cfg("history_window", 6)
        consciousness, history, facts = await asyncio.gather(
            self._get_consciousness(),
            self._get_recent_history(n=history_window),
            self._search_semantic_memory(query),
            return_exceptions=True,
        )
        return {
            "consciousness": consciousness if isinstance(consciousness, str) else "",
            "history": history if isinstance(history, list) else [],
            "facts": facts if isinstance(facts, list) else [],
        }

    async def _bootstrap_exchange_count(self):
        """Load exchange count from DB on first use so rewrite survives restarts."""
        if self._loaded:
            return
        try:
            from dex.storage.supabase_client import get_client
            client = get_client()
            # Count rows in chat_history as proxy for past exchanges
            result = client.table("chat_history").select("id", count="exact").execute()
            db_count = (result.count or 0) // 2  # user+assistant pairs
            # Also check consciousness table for stored count
            con = client.table("consciousness").select("exchange_count").eq("id", 1).execute()
            if con.data:
                stored = con.data[0].get("exchange_count", 0) or 0
                self._exchange_count = max(db_count, stored)
            else:
                self._exchange_count = db_count
            self._loaded = True
            log.info("exchange_count_bootstrapped", count=self._exchange_count)
        except Exception as e:
            log.debug("bootstrap_failed", error=str(e))
            self._loaded = True

    async def record_exchange(self, user_msg: str, assistant_msg: str):
        """
        Persist exchange to chat_history, then fire async tasks for
        fact extraction and (every 10 exchanges) consciousness rewrite.
        Never blocks the response path.
        """
        if not self._loaded:
            await self._bootstrap_exchange_count()

        try:
            await self._save_to_history("user", user_msg)
            await self._save_to_history("assistant", assistant_msg)
        except Exception as e:
            log.error("history_save_failed", error=str(e))

        self._exchange_count += 1

        # Keep strong refs so GC doesn't kill tasks mid-execution
        t1 = asyncio.create_task(self._extract_facts(user_msg, assistant_msg))
        self._bg_tasks.add(t1)
        t1.add_done_callback(self._bg_tasks.discard)

        rewrite_every = _mem_cfg("consciousness_rewrite_every", 10)
        if self._exchange_count % rewrite_every == 0:
            t2 = asyncio.create_task(self._rewrite_consciousness())
            self._bg_tasks.add(t2)
            t2.add_done_callback(self._bg_tasks.discard)

    async def clear(self):
        """Clear all three tiers: chat_history, consciousness, and Qdrant semantic facts."""
        try:
            from dex.storage.supabase_client import purge_table
            purge_table("chat_history", pk="id", pk_is_int=True)
            purge_table("consciousness", pk="id", pk_is_int=True)
        except Exception as e:
            log.error("memory_clear_db_failed", error=str(e))

        try:
            from dex.rag.qdrant_client import get_client as get_qdrant, MEMORY_COLLECTION
            from dex.rag.embedder import EMBEDDING_DIM
            from qdrant_client import models
            qdrant = get_qdrant()
            try:
                qdrant.delete_collection(MEMORY_COLLECTION)
            except Exception:
                pass
            qdrant.create_collection(
                collection_name=MEMORY_COLLECTION,
                vectors_config=models.VectorParams(size=EMBEDDING_DIM, distance=models.Distance.COSINE),
            )
        except Exception as e:
            log.error("memory_clear_qdrant_failed", error=str(e))

        self._consciousness_cache = ""
        self._exchange_count = 0
        self._loaded = False
        log.info("memory_cleared")

    # --- Tier 3: Chat History ---

    async def _save_to_history(self, role: str, content: str):
        from dex.storage.supabase_client import get_client
        client = get_client()
        max_chars = _mem_cfg("history_max_chars", 2000)
        client.table("chat_history").insert({
            "role": role,
            "content": content[:max_chars],
        }).execute()

    async def _get_recent_history(self, n: int = 6) -> list[dict]:
        try:
            from dex.storage.supabase_client import get_client
            client = get_client()
            result = (
                client.table("chat_history")
                .select("role, content")
                .order("created_at", desc=True)
                .limit(n)
                .execute()
            )
            rows = result.data or []
            return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
        except Exception as e:
            log.warning("history_fetch_failed", error=str(e))
            return []

    # --- Tier 1: Consciousness ---

    async def _get_consciousness(self) -> str:
        if self._consciousness_cache:
            return self._consciousness_cache
        try:
            from dex.storage.supabase_client import get_client
            client = get_client()
            result = (
                client.table("consciousness")
                .select("content, exchange_count")
                .eq("id", 1)
                .execute()
            )
            if result.data:
                row = result.data[0]
                self._consciousness_cache = row["content"]
                self._exchange_count = row.get("exchange_count", 0)
                self._loaded = True
                return self._consciousness_cache
        except Exception as e:
            log.warning("consciousness_fetch_failed", error=str(e))
        return ""

    async def _rewrite_consciousness(self):
        """Rewrite consciousness doc from recent history + current state. Fire-and-forget."""
        try:
            from dex.llm.router import call as llm_call
            history = await self._get_recent_history(n=20)
            history_text = "\n".join(
                f"{m['role'].upper()}: {m['content']}" for m in history
            )
            current = await self._get_consciousness()

            prompt = (
                "You are updating DEX's consciousness — a compact persistent self-model (~400 tokens).\n\n"
                f"Current consciousness:\n{current or 'None yet.'}\n\n"
                f"Recent conversation:\n{history_text}\n\n"
                "Rewrite with these sections: current_focus, user_profile (1-2 lines), "
                "open_items (list), recent_activity (last 3 things done). "
                "Be terse. No fluff. Plain text."
            )

            result = await llm_call(
                "summarize",
                [{"role": "user", "content": prompt}],
                max_tokens=512,
                temperature=0.2,
            )

            new_content = result.text.strip()

            from dex.storage.supabase_client import get_client
            client = get_client()
            client.table("consciousness").upsert({
                "id": 1,
                "content": new_content,
                "exchange_count": self._exchange_count,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).execute()

            self._consciousness_cache = new_content
            log.info("consciousness_rewritten", length=len(new_content))
        except Exception as e:
            log.error("consciousness_rewrite_failed", error=str(e))

    # --- Tier 2: Semantic Memory ---

    async def _search_semantic_memory(self, query: str) -> list[str]:
        """Embed query, retrieve top-K semantically relevant facts from Qdrant."""
        try:
            from dex.rag.embedder import embed_query
            from dex.rag.qdrant_client import search_vectors, MEMORY_COLLECTION

            vector = await embed_query(query)
            if not vector:
                return []

            top_k = _mem_cfg("semantic_top_k", 5)
            results = search_vectors(MEMORY_COLLECTION, vector, top_k=top_k)
            return [r.get("fact", "") for r in results if r.get("fact")]
        except Exception as e:
            log.debug("semantic_search_failed", error=str(e))
            return []

    async def _extract_facts(self, user_msg: str, assistant_msg: str):
        """Extract notable facts from exchange, embed, store in Qdrant. Fire-and-forget."""
        try:
            from dex.llm.router import call as llm_call

            prompt = (
                "Extract 1-3 facts from this exchange that DEX should remember long-term.\n"
                "Focus on: user preferences, job search goals, constraints, key decisions, feedback.\n"
                "Skip generic replies. Return ONLY a JSON array of strings, or [] if nothing notable.\n\n"
                f"USER: {user_msg[:500]}\n"
                f"ASSISTANT: {assistant_msg[:300]}\n\n"
                "JSON array:"
            )

            result = await llm_call(
                "summarize",
                [{"role": "user", "content": prompt}],
                max_tokens=256,
                temperature=0.1,
                json_mode=True,
            )

            text = result.text.strip()
            try:
                facts = json.loads(text)
            except json.JSONDecodeError:
                match = re.search(r'\[.*?\]', text, re.DOTALL)
                if not match:
                    return
                facts = json.loads(match.group())

            if not isinstance(facts, list) or not facts:
                return

            from dex.rag.embedder import embed_texts
            from dex.rag.qdrant_client import upsert_points, MEMORY_COLLECTION
            import hashlib

            vectors = await embed_texts(facts, task="retrieval.passage")
            if not vectors:
                return

            ids = [hashlib.md5(f.encode()).hexdigest() for f in facts]
            payloads = [
                {"fact": f, "created_at": datetime.now(timezone.utc).isoformat()}
                for f in facts
            ]
            upsert_points(MEMORY_COLLECTION, ids, vectors, payloads)
            log.info("facts_stored", count=len(facts))
        except Exception as e:
            log.debug("fact_extraction_failed", error=str(e))


# Singleton
_manager: MemoryManager | None = None


def get_memory_manager() -> MemoryManager:
    global _manager
    if _manager is None:
        _manager = MemoryManager()
    return _manager
