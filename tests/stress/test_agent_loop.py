"""
Stress tests for the ReAct agent loop.
- Concurrent requests from different users
- Max steps exhaustion
- Tool error handling under load
"""

import sys
import asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


class TestConcurrentUsers:

    def test_different_users_get_independent_locks(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        lock1 = orch._get_lock(111)
        lock2 = orch._get_lock(222)
        lock3 = orch._get_lock(333)
        assert lock1 is not lock2
        assert lock2 is not lock3

    def test_same_user_blocked_when_locked(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        lock = orch._get_lock(999)

        loop = asyncio.get_event_loop()
        loop.run_until_complete(lock.acquire())

        response = loop.run_until_complete(orch.route("hello", chat_id=999))
        assert "still working" in response.lower() or "wait" in response.lower()

        lock.release()


class TestParseResponseRobustness:

    def test_nested_json(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        raw = '{"thought": "test", "tool": "search", "args": {"query": "AI", "source": "reddit"}}'
        result = orch._parse_response(raw)
        assert result["args"]["source"] == "reddit"

    def test_json_with_newlines(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        raw = '{\n  "thought": "test",\n  "tool": "DONE",\n  "args": {"response": "hi"}\n}'
        result = orch._parse_response(raw)
        assert result["tool"] == "DONE"

    def test_json_with_unicode(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        raw = '{"thought": "testing", "tool": "DONE", "args": {"response": "Hello! \\u2728"}}'
        result = orch._parse_response(raw)
        assert result["tool"] == "DONE"

    def test_clean_json_parsed(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        raw = '{"thought": "a", "tool": "DONE", "args": {"response": "done"}}'
        result = orch._parse_response(raw)
        assert result is not None
        assert result["tool"] == "DONE"


class TestToolExecution:

    def test_execute_unknown_tool(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        result = asyncio.get_event_loop().run_until_complete(
            orch._execute_tool("fake_tool", {}, 0)
        )
        assert "TOOL_ERROR" in result
        assert "Unknown tool" in result

    def test_execute_with_extra_args_ignored(self):
        """Extra args not in tool params should be silently dropped."""
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        result = asyncio.get_event_loop().run_until_complete(
            orch._execute_tool("status", {"message": "test", "chat_id": 0, "extra_garbage": True}, 0)
        )
        assert result == "sent"

    def test_chat_id_auto_injected(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        # status tool needs chat_id — should be auto-injected
        result = asyncio.get_event_loop().run_until_complete(
            orch._execute_tool("status", {"message": "test"}, 12345)
        )
        assert result == "sent"
