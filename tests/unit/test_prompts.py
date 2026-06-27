"""
Unit tests for dex/agents/prompts.py — system prompt generation.
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


class TestBuildSystemPrompt:

    def test_contains_identity(self):
        from dex.agents.prompts import build_system_prompt
        from dex.agents.base import DEX_IDENTITY
        prompt = build_system_prompt([])
        assert "DEX" in prompt
        assert "PHILIP SIMON DEROCK" in prompt

    def test_contains_react_instructions(self):
        from dex.agents.prompts import build_system_prompt
        prompt = build_system_prompt([])
        assert "THINK" in prompt or "Think" in prompt
        assert "DONE" in prompt
        assert "tool" in prompt.lower()

    def test_contains_tools_section(self):
        from dex.agents.prompts import build_system_prompt
        schemas = [{"name": "search", "description": "Search jobs", "parameters": {"query": "str"}}]
        prompt = build_system_prompt(schemas)
        assert "search" in prompt
        assert "[TOOLS]" in prompt

    def test_contains_response_format(self):
        from dex.agents.prompts import build_system_prompt
        prompt = build_system_prompt([])
        assert "thought" in prompt
        assert "DONE" in prompt
        assert "JSON" in prompt

    def test_contains_rules(self):
        from dex.agents.prompts import build_system_prompt
        prompt = build_system_prompt([])
        assert "[RULES]" in prompt
        assert "status" in prompt  # rule about calling status before slow tools

    def test_contains_workflow_examples(self):
        from dex.agents.prompts import build_system_prompt
        prompt = build_system_prompt([])
        assert "[WORKFLOW EXAMPLES]" in prompt

    def test_resume_included_when_provided(self):
        from dex.agents.prompts import build_system_prompt
        prompt = build_system_prompt([], resume_summary="Expert in Python and ML")
        assert "Expert in Python and ML" in prompt
        assert "[USER RESUME]" in prompt

    def test_no_resume_section_when_empty(self):
        from dex.agents.prompts import build_system_prompt
        prompt = build_system_prompt([], resume_summary="")
        assert "[USER RESUME]" not in prompt

    def test_all_registered_tools_in_prompt(self):
        from dex.agents.prompts import build_system_prompt
        from dex.agents.tools import build_registry
        reg = build_registry()
        schemas = reg.get_schemas()
        prompt = build_system_prompt(schemas)
        for s in schemas:
            assert s["name"] in prompt, f"Tool {s['name']} not in system prompt"


class TestFormatTools:

    def test_format_tools_empty(self):
        from dex.agents.prompts import _format_tools
        result = _format_tools([])
        assert "[TOOLS]" in result

    def test_format_tools_with_params(self):
        from dex.agents.prompts import _format_tools
        schemas = [{"name": "search", "description": "Search", "parameters": {"query": "str"}}]
        result = _format_tools(schemas)
        assert "search(query: str)" in result

    def test_format_tools_without_params(self):
        from dex.agents.prompts import _format_tools
        schemas = [{"name": "get_health", "description": "Health check", "parameters": {}}]
        result = _format_tools(schemas)
        assert "get_health()" in result


class TestBuildMetaPrompt:

    def test_meta_prompt_contains_resume(self):
        from dex.agents.prompts import build_meta_prompt
        prompt = build_meta_prompt("Python developer with 5 years experience")
        assert "Python developer" in prompt

    def test_meta_prompt_truncates_long_resume(self):
        from dex.agents.prompts import build_meta_prompt
        long_resume = "x" * 5000
        prompt = build_meta_prompt(long_resume)
        # Resume should be truncated to 2000 chars
        assert len(prompt) < 5000

    def test_meta_prompt_empty_resume(self):
        from dex.agents.prompts import build_meta_prompt
        prompt = build_meta_prompt("")
        assert "Resume:" in prompt
