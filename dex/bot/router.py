"""
Bot router — thin wrapper bridging Telegram handlers to the Orchestrator.

Also owns the interactive YES/NO permission gate used by JobPipeline
when the number of new jobs exceeds the configured threshold.
"""

import asyncio
from dex.agents import get_orchestrator

# Pending interactive confirmation future (set when pipeline needs approval)
_pending_confirmation: asyncio.Future | None = None


async def route_message(text: str, chat_id: int | None = None) -> str:
    """Route a text message through the orchestrator. Returns response string."""
    orchestrator = get_orchestrator()
    return await orchestrator.route(text, chat_id=chat_id)


def has_pending_confirmation() -> bool:
    """True if a pipeline is currently waiting for YES/NO."""
    return _pending_confirmation is not None and not _pending_confirmation.done()


def resolve_confirmation(text: str) -> bool:
    """
    Called by handle_message before routing.
    If a pipeline is waiting for YES/NO, resolves it and returns True (message consumed).
    """
    global _pending_confirmation
    if _pending_confirmation and not _pending_confirmation.done():
        _pending_confirmation.set_result(text.strip().upper() == "YES")
        return True
    return False


async def _ask_admin(question: str, bot, chat_id: int) -> bool:
    """Send question to admin and wait up to 15 min for YES/NO reply."""
    global _pending_confirmation
    loop = asyncio.get_event_loop()
    _pending_confirmation = loop.create_future()
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=f"{question}\n\nReply *YES* to confirm, anything else cancels.",
            parse_mode="Markdown",
        )
        return await asyncio.wait_for(asyncio.shield(_pending_confirmation), timeout=900)
    except asyncio.TimeoutError:
        await bot.send_message(
            chat_id=chat_id,
            text="Confirmation timed out (15 min). Jobs were not processed.\nRun the search again to retry.",
        )
        return False
    finally:
        _pending_confirmation = None


def make_permission_callback(bot, default_chat_id: int):
    """Return an async callback suitable for JobPipeline.set_permission_callback().
    Uses the originating chat_id if provided, falls back to admin DM.
    """
    async def _cb(question: str, chat_id: int | None = None) -> bool:
        return await _ask_admin(question, bot, chat_id or default_chat_id)
    return _cb
