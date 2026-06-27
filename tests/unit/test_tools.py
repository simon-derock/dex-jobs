"""
Unit tests for dex/agents/tools.py — tool registry and tool wrappers.
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest
import asyncio


class TestToolRegistry:

    def test_build_registry_returns_registry(self):
        from dex.agents.tools import build_registry, ToolRegistry
        reg = build_registry()
        assert isinstance(reg, ToolRegistry)

    def test_all_22_tools_registered(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        assert len(reg.tool_names()) == 23  # 23 tools registered

    def test_get_existing_tool(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        tool = reg.get("search")
        assert tool is not None
        assert tool.name == "search"

    def test_get_nonexistent_tool(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        assert reg.get("nonexistent") is None

    def test_tool_names_returns_list(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        names = reg.tool_names()
        assert isinstance(names, list)
        assert "search" in names
        assert "get_db" in names
        assert "status" in names
        assert "send" in names

    def test_get_schemas_returns_list_of_dicts(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        schemas = reg.get_schemas()
        assert isinstance(schemas, list)
        assert len(schemas) > 0
        for s in schemas:
            assert "name" in s
            assert "description" in s
            assert "parameters" in s

    def test_each_tool_has_callable_fn(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        for name in reg.tool_names():
            tool = reg.get(name)
            assert callable(tool.fn), f"Tool {name} fn is not callable"

    def test_each_tool_has_description(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        for name in reg.tool_names():
            tool = reg.get(name)
            assert len(tool.description) > 10, f"Tool {name} has no description"

    def test_tool_schemas_have_name_field(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        schemas = reg.get_schemas()
        names_in_schemas = {s["name"] for s in schemas}
        assert names_in_schemas == set(reg.tool_names())


class TestToolDef:

    def test_tooldef_dataclass(self):
        from dex.agents.tools import ToolDef

        async def dummy():
            return "ok"

        t = ToolDef(name="test", description="test tool", parameters={}, fn=dummy)
        assert t.name == "test"
        assert t.description == "test tool"


class TestToolErrorWrapping:

    def test_error_wrapping_returns_tool_error(self):
        """Tools wrapped with _wrap should catch exceptions and return TOOL_ERROR strings."""
        from dex.agents.tools import build_registry
        reg = build_registry()
        # get_job with empty id — should handle gracefully via TOOL_ERROR or normal error msg
        tool = reg.get("get_job")
        result = asyncio.get_event_loop().run_until_complete(tool.fn(job_id=""))
        assert "TOOL_ERROR" in result or "required" in result.lower()

    def test_add_key_missing_params(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        tool = reg.get("add_key")
        result = asyncio.get_event_loop().run_until_complete(tool.fn(service="", api_key=""))
        assert "TOOL_ERROR" in result or "required" in result.lower()

    def test_mark_applied_missing_id(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        tool = reg.get("mark_applied")
        result = asyncio.get_event_loop().run_until_complete(tool.fn(job_id=""))
        assert "TOOL_ERROR" in result or "required" in result.lower()


class TestStatusTool:

    def test_status_no_chat_id_no_crash(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        tool = reg.get("status")
        result = asyncio.get_event_loop().run_until_complete(tool.fn(chat_id=0, message="test"))
        assert result == "sent"

    def test_status_empty_message_no_crash(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        tool = reg.get("status")
        result = asyncio.get_event_loop().run_until_complete(tool.fn(chat_id=123, message=""))
        assert result == "sent"


class TestResetTool:

    def test_reset_no_target_returns_options(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        tool = reg.get("reset")
        result = asyncio.get_event_loop().run_until_complete(tool.fn(target=""))
        assert "Reset options" in result

    def test_reset_invalid_target_returns_options(self):
        from dex.agents.tools import build_registry
        reg = build_registry()
        tool = reg.get("reset")
        result = asyncio.get_event_loop().run_until_complete(tool.fn(target="banana"))
        assert "Reset options" in result
