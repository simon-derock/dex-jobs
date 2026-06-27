"""
DEX Telegram Bot — main entry point.

Polling mode on Oracle VM. Always-on, no webhooks.
Admin-only access via ADMIN_CHAT_ID.
Guest access for job search via ALLOWED_USERS (comma-separated IDs) or ALLOW_ALL_USERS=true.
"""

import os
import asyncio
from pathlib import Path

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

from telegram import Update, BotCommand
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

from dex.utils.logger import get_logger
from dex.agents.base import DEX_IDENTITY

log = get_logger("bot")

ADMIN_CHAT_ID = int(os.environ.get("ADMIN_CHAT_ID", "0"))
GROUP_CHAT_ID = int(os.environ.get("GROUP_CHAT_ID", "0"))
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")

# Guest users: can search/browse jobs but cannot change config, reset, add keys, or upload files.
# Set ALLOW_ALL_USERS=true to open to everyone, or ALLOWED_USERS=id1,id2,... for specific users.
_ALLOW_ALL = os.environ.get("ALLOW_ALL_USERS", "").lower() in ("true", "1", "yes")
_ALLOWED_USERS: set[int] = set(
    int(x.strip()) for x in os.environ.get("ALLOWED_USERS", "").split(",") if x.strip().isdigit()
)

# Commands that only admin can run
_ADMIN_ONLY_TOOLS = frozenset({
    "reset", "add_key", "update_config", "export_xlsx",
    "salary_check",  # uses expensive LLM credits
})

# Global bot reference — set once in post_init, used anywhere to push messages
_bot = None


def _sanitize_markdown(text: str) -> str:
    """
    Normalize LLM output to Telegram Markdown v1 before sending.

    Passes (in order):
    0. Stash [text](url) link syntax — URLs are restored after all processing
       so underscores inside URLs never trigger italic mode.
    1. **double bold** → *single bold*
    2. __double italic__ → _single italic_
    3. Strip heading markers (# ## ###)
    4. Strip --- horizontal rules
    5. Remove * nested inside _italic_ spans (breaks Telegram v1 parser)
    6. Remove _ nested inside *bold* spans (same reason)
    7. Per-line: drop the rightmost unmatched bare * or _ if count is odd.
       This prevents a single stray underscore (e.g. in a raw URL) from
       flipping italic mode on for every card that follows it in the message.
    8. Restore stashed [text](url) links.
    """
    import re as _re
    if not text:
        return text

    # 0. Stash [text](url) links — Telegram does not parse the URL portion for
    #    markdown, but our own steps 5-7 would mangle underscores inside it.
    #    Use a null-byte sentinel that cannot appear in normal Telegram text.
    _stash: list[str] = []
    def _save_link(m: "_re.Match") -> str:
        _stash.append(m.group(0))
        return f"\x00L{len(_stash) - 1}\x00"
    text = _re.sub(r'\[([^\]\n]{1,200})\]\(([^)\n]{1,2000})\)', _save_link, text)

    # 1. **bold** → *bold*  |  lone ** with no content → stripped
    text = _re.sub(r'\*\*(.+?)\*\*', r'*\1*', text, flags=_re.DOTALL)
    text = _re.sub(r'\*\*', '', text)  # bare ** left over → remove
    # 2. __italic__ → _italic_
    text = _re.sub(r'__(.+?)__', r'_\1_', text, flags=_re.DOTALL)
    # 3. Strip headings
    text = _re.sub(r'^#{1,6}\s+', '', text, flags=_re.MULTILINE)
    # 4. Strip horizontal rules (--- or *** or ___)
    text = _re.sub(r'^[-*_]{3,}\s*$', '', text, flags=_re.MULTILINE)
    # 5. Inside _italic_ spans, remove any * — they would close/open bold unexpectedly.
    #    Non-greedy, handles multiple spans per line.
    text = _re.sub(
        r'_([^_\n]+)_',
        lambda m: '_' + m.group(1).replace('*', '') + '_',
        text,
    )
    # 6. Inside *bold* spans, remove any bare _ that would start an italic span.
    text = _re.sub(
        r'\*([^*\n]+)\*',
        lambda m: '*' + m.group(1).replace('_', '') + '*',
        text,
    )
    # 7. Per-line: balance both * and _ independently.
    #    Telegram's MarkdownV1 parser is stateful across the whole message — a single
    #    unbalanced _ on one card's URL line flips italic mode on for all subsequent
    #    cards, breaking their *bold* titles.  Enforcing per-line balance prevents
    #    italic/bold state from leaking across card boundaries.
    lines = text.split('\n')
    balanced = []
    for line in lines:
        # Balance *
        star_pos = [
            i for i, c in enumerate(line)
            if c == '*' and (i == 0 or line[i - 1] != '\\')
        ]
        if len(star_pos) % 2 != 0:
            drop = star_pos[-1]
            line = line[:drop] + line[drop + 1:]
        # Balance _ — prevents a lone underscore in a raw URL from leaking italic
        # state into the next card.  Lines that carry _why_fit_ have exactly 2
        # underscores (balanced) so they are never affected.
        us_pos = [
            i for i, c in enumerate(line)
            if c == '_' and (i == 0 or line[i - 1] != '\\')
        ]
        if len(us_pos) % 2 != 0:
            drop = us_pos[-1]
            line = line[:drop] + line[drop + 1:]
        balanced.append(line)
    text = '\n'.join(balanced)

    # 8. Restore stashed [text](url) links.
    for idx, link in enumerate(_stash):
        text = text.replace(f"\x00L{idx}\x00", link)

    return text


async def send_to_chat(chat_id: int, text: str):
    """Push a message to any chat. Respects Telegram flood control (RetryAfter)."""
    bot = _get_bot()
    if not bot or not chat_id:
        return
    text = _sanitize_markdown(text)
    for chunk in _split_message(text):
        for attempt in range(3):
            try:
                await bot.send_message(chat_id=chat_id, text=chunk, parse_mode="Markdown")
                break
            except Exception as e:
                # Respect Telegram flood control — wait the requested time then retry
                retry_after = getattr(e, "retry_after", None)
                if retry_after:
                    await asyncio.sleep(retry_after + 1)
                    continue
                # Markdown parse error — retry as plain text
                try:
                    await bot.send_message(chat_id=chat_id, text=chunk)
                except Exception:
                    pass
                break


def _get_bot():
    """Resolve bot instance — works whether main.py runs as __main__ or dex.bot.main."""
    import sys
    bot = globals().get("_bot")
    if bot is None:
        main = sys.modules.get("__main__")
        bot = getattr(main, "_bot", None)
    return bot


async def send_document_to_chat(chat_id: int, filename: str, content: bytes, caption: str = ""):
    """Send a file to any chat. Falls back to ADMIN_CHAT_ID DM if group send fails."""
    bot = _get_bot()
    if not bot or not chat_id:
        log.warning("send_document_skipped", reason="no bot or chat_id", filename=filename)
        return
    import io
    try:
        await bot.send_document(
            chat_id=chat_id,
            document=io.BytesIO(content),
            filename=filename,
            caption=caption,
        )
        log.info("document_sent", chat_id=chat_id, filename=filename, size=len(content))
    except Exception as e:
        log.warning("document_send_failed", chat_id=chat_id, filename=filename, error=str(e)[:200])
        # Fallback: send to admin DM if group send failed
        if chat_id != ADMIN_CHAT_ID and ADMIN_CHAT_ID:
            try:
                await bot.send_document(
                    chat_id=ADMIN_CHAT_ID,
                    document=io.BytesIO(content),
                    filename=filename,
                    caption=f"[Group send failed — fallback to DM]\n{caption}",
                )
                log.info("document_sent_dm_fallback", filename=filename)
            except Exception as e2:
                log.error("document_dm_fallback_failed", error=str(e2)[:200])


def is_admin(update: Update) -> bool:
    """Admin check by user ID — works in DMs and groups."""
    return update.effective_user and update.effective_user.id == ADMIN_CHAT_ID


def is_allowed(update: Update) -> bool:
    """Access check: admin always passes; group members pass if message is from the group chat."""
    if is_admin(update):
        return True
    if not update.effective_user or not update.effective_chat:
        return False
    # Anyone messaging from the configured group gets guest access
    if GROUP_CHAT_ID and update.effective_chat.id == GROUP_CHAT_ID:
        return True
    # Explicit allow-list or open mode for DMs
    if _ALLOW_ALL:
        return True
    return update.effective_user.id in _ALLOWED_USERS


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    await update.message.reply_text(
        "DEX online. Built by Philip Simon Derock.\n\n"
        "Send me a command or just tell me what you need.\n"
        "Type 'help' for a command reference."
    )
    log.info("start_command", chat_id=update.effective_chat.id)


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/status — system health + credits."""
    if not is_admin(update):
        return
    await update.message.chat.send_action("typing")
    try:
        from dex.bot.router import route_message
        response = await route_message("status", chat_id=update.effective_chat.id)
        for chunk in _split_message(_sanitize_markdown(response)):
            try:
                await update.message.reply_text(chunk, parse_mode="Markdown")
            except Exception:
                await update.message.reply_text(chunk)
    except Exception as e:
        await update.message.reply_text(f"Status check failed: {str(e)[:300]}")


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/help — command reference."""
    if not is_admin(update):
        return
    await update.message.chat.send_action("typing")
    try:
        from dex.bot.router import route_message
        response = await route_message("help", chat_id=update.effective_chat.id)
        for chunk in _split_message(_sanitize_markdown(response)):
            try:
                await update.message.reply_text(chunk, parse_mode="Markdown")
            except Exception:
                await update.message.reply_text(chunk)
    except Exception as e:
        await update.message.reply_text(f"Help failed: {str(e)[:300]}")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Route every message through the orchestrator."""
    user = update.effective_user
    chat = update.effective_chat
    log.info("raw_message", user_id=user.id if user else None,
             chat_id=chat.id if chat else None, chat_type=chat.type if chat else None)

    if not is_allowed(update):
        log.warning("access_denied", user_id=user.id if user else None)
        return

    text = update.message.text
    if not text:
        return

    # In group chats, only respond when bot is mentioned (@botname)
    chat = update.effective_chat
    is_group = chat.type in ("group", "supergroup")
    if is_group:
        bot_username = context.bot.username
        mention = f"@{bot_username}"
        if mention.lower() not in text.lower():
            return
        # Strip the mention from text before routing (case-insensitive)
        import re as _re
        text = _re.sub(_re.escape(mention), "", text, flags=_re.IGNORECASE).strip()
        if not text:
            return

    chat_id = chat.id
    log.info("message_received", chat_id=chat_id, text=text[:100])

    # Check if pipeline is waiting for YES/NO confirmation — consume and resolve
    from dex.bot.router import resolve_confirmation, has_pending_confirmation
    is_confirmation = text.strip().upper() in ("YES", "NO", "Y", "N")
    if is_confirmation and has_pending_confirmation():
        if resolve_confirmation(text):
            confirmed = text.strip().upper() in ("YES", "Y")
            await update.message.reply_text("Processing..." if confirmed else "Cancelled.")
            return
        # If resolve_confirmation returned False but has_pending was True,
        # it resolved between the two checks — just fall through to normal routing

    # Guests: block admin-only tool keywords early (before hitting the LLM)
    if not is_admin(update):
        import re as _re2
        _text_lower = text.lower()
        _blocked = any(
            _re2.search(rf'\b{tool}\b', _text_lower)
            for tool in ("reset", "add.?key", "update.?config", "export", "salary.?check")
        )
        if _blocked:
            await update.message.reply_text("Sorry, that command is restricted to the admin.")
            return

    # Show typing indicator
    await update.message.chat.send_action("typing")

    try:
        from dex.bot.router import route_message
        response = await asyncio.wait_for(
            route_message(text, chat_id=chat_id),
            timeout=600,  # 10 min — exhaustive scraping can take 3-4 min per round
        )

        for chunk in _split_message(_sanitize_markdown(response)):
            try:
                await update.message.reply_text(chunk, parse_mode="Markdown")
            except Exception:
                # Fallback: strip markdown and send as plain text
                await update.message.reply_text(chunk)

        log.info("response_sent", chat_id=chat_id, length=len(response))

    except asyncio.TimeoutError:
        log.error("handle_timeout", chat_id=chat_id, text=text[:100])
        await update.message.reply_text("Request timed out (5 min). Try a simpler query.")
    except Exception as e:
        log.error("handle_failed", chat_id=chat_id, error=str(e))
        await update.message.reply_text(f"Something went wrong: {str(e)[:200]}")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle file uploads (resume, etc.)."""
    if not is_admin(update):
        return

    doc = update.message.document
    if not doc:
        return

    filename = doc.file_name or "unknown"
    log.info("document_received", filename=filename, size=doc.file_size)

    # Download file
    file = await doc.get_file()
    data = await file.download_as_bytearray()

    # Detect type and route
    lower = filename.lower()
    if lower.endswith((".pdf", ".docx", ".txt")) and ("resume" in lower or "cv" in lower):
        bucket = "resumes"
    elif lower.endswith((".pdf", ".docx", ".txt")):
        # Ask user what this is, or default to resume
        caption = (update.message.caption or "").lower()
        bucket = "resumes" if "resume" in caption or "cv" in caption else "documents"
    else:
        await update.message.reply_text("Unsupported file type. Send PDF, DOCX, or TXT.")
        return

    from dex.storage.supabase_client import upload_file
    content_type = "application/pdf" if lower.endswith(".pdf") else "application/octet-stream"
    path = await upload_file(bucket, filename, bytes(data), content_type)

    await update.message.reply_text(f"File uploaded to {path}. Processing...")
    log.info("document_uploaded", filename=filename, bucket=bucket)

    # If resume, run the ingestion pipeline (chunk + embed into Qdrant)
    if bucket == "resumes":
        try:
            from dex.rag.resume import ingest_resume
            chunks = await ingest_resume(bytes(data), filename)
            await update.message.reply_text(
                f"Resume processed: {chunks} chunks embedded. "
                f"I'll use this for job scoring and cover letters."
            )
            log.info("resume_ingested", filename=filename, chunks=chunks)
        except Exception as e:
            log.error("resume_ingest_failed", error=str(e))
            await update.message.reply_text(f"Upload succeeded but embedding failed: {str(e)[:200]}")


async def post_init(app: Application):
    """Run after bot starts — init subsystems."""
    log.info("initializing_subsystems")

    # Init Supabase tables (safe — CREATE TABLE IF NOT EXISTS)
    try:
        from dex.storage.supabase_client import init_tables
        await init_tables()
    except Exception as e:
        log.warning("db_init_failed", error=str(e))

    # Init LLM providers
    from dex.llm import init_providers
    init_providers()

    # Init Qdrant collections
    try:
        from dex.rag.qdrant_client import init_collections
        await init_collections()
    except Exception as e:
        log.warning("qdrant_init_failed", error=str(e))

    # Seed default configs
    try:
        from dex.storage.config_engine import seed_defaults
        await seed_defaults()
    except Exception as e:
        log.warning("config_seed_failed", error=str(e))

    # Seed env vars into vault (CEREBRAS_API_KEY_1, MISTRAL_API_KEY_2, etc.)
    try:
        from dex.scraping.vault import seed_env_keys
        await seed_env_keys()
    except Exception as e:
        log.warning("vault_seed_failed", error=str(e))

    # Start scheduler
    try:
        from dex.utils.scheduler import setup_schedules
        await setup_schedules()
    except Exception as e:
        log.warning("scheduler_failed", error=str(e))

    # Wire interactive YES/NO permission gate for job pipeline
    from dex.bot.router import make_permission_callback
    from dex.agents import set_permission_callback
    set_permission_callback(make_permission_callback(app.bot, ADMIN_CHAT_ID))
    log.info("permission_gate_wired", admin_chat_id=ADMIN_CHAT_ID)

    # Expose global bot ref so orchestrator can push to any chat
    global _bot
    _bot = app.bot
    log.info("bot_ref_wired", group_chat_id=GROUP_CHAT_ID or "not set")

    # Warm up orchestrator (meta-prompt personalization) — non-blocking
    try:
        from dex.agents import get_orchestrator
        orch = get_orchestrator()
        asyncio.create_task(orch.warm_up())
        log.info("orchestrator_warm_up_scheduled")
    except Exception as e:
        log.warning("orchestrator_warm_up_failed", error=str(e))

    # Set bot commands
    commands = [
        BotCommand("start", "Initialize DEX"),
        BotCommand("status", "System health + credits"),
        BotCommand("help", "Command reference"),
    ]
    await app.bot.set_my_commands(commands)

    log.info("dex_online")


def _split_message(text: str, max_bytes: int = 4000) -> list[str]:
    """
    Split message into Telegram-safe chunks measured in UTF-8 bytes.
    Uses 4000 bytes (not 4096) to leave headroom for Telegram's byte counting.
    Splits at the last newline before the byte limit to avoid breaking markdown entities.
    """
    chunks = []
    while text:
        encoded = text.encode("utf-8")
        if len(encoded) <= max_bytes:
            chunks.append(text)
            break
        # Binary-search for the character position that fits within max_bytes
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(text[:mid].encode("utf-8")) <= max_bytes:
                lo = mid
            else:
                hi = mid - 1
        # Walk back to last newline to avoid splitting mid-entity
        split_at = text.rfind("\n", 0, lo)
        if split_at <= 0:
            split_at = lo  # no newline found — hard split
        chunks.append(text[:split_at])
        text = text[split_at:].lstrip("\n")
    return chunks


def main():
    """Start DEX bot with polling."""
    if not BOT_TOKEN:
        log.error("no_bot_token")
        print("TELEGRAM_BOT_TOKEN not set. Add it to .env")
        return

    if not ADMIN_CHAT_ID:
        log.warning("no_admin_chat_id", msg="Bot will reject all messages until ADMIN_CHAT_ID is set")

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    # Handlers
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & (filters.ChatType.PRIVATE | filters.ChatType.GROUPS),
        handle_message,
    ))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))

    log.info("polling_started")
    print("DEX is alive. Polling for messages...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
