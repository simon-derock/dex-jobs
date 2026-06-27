"""
Agent layer — initialize orchestrator and all persona agents.
"""

from dex.agents.orchestrator import Orchestrator
from dex.agents.scout import Scout
from dex.agents.analyst import Analyst
from dex.agents.writer import Writer
from dex.agents.reporter import Reporter
from dex.agents.optimizer import Optimizer
from dex.agents.oracle import Oracle
from dex.agents.networker import Networker

_orchestrator: Orchestrator | None = None
_permission_callback = None


def set_permission_callback(cb):
    """Wire the interactive YES/NO confirmation callback into the pipeline."""
    global _permission_callback
    _permission_callback = cb


def get_permission_callback():
    return _permission_callback


def get_orchestrator() -> Orchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = init_agents()
    return _orchestrator


def init_agents() -> Orchestrator:
    """Create orchestrator and register all persona agents."""
    from dex.llm import init_providers
    init_providers()
    orchestrator = Orchestrator()
    orchestrator.register_agent(Scout())
    orchestrator.register_agent(Analyst())
    orchestrator.register_agent(Writer())
    orchestrator.register_agent(Reporter())
    orchestrator.register_agent(Optimizer())
    orchestrator.register_agent(Oracle())
    orchestrator.register_agent(Networker())
    return orchestrator
