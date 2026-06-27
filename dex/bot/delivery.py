"""
Background delivery — drains the Supabase 'queued' jobs to Telegram in batches.

Runs as an asyncio background task. Sends 3-5 job cards per Telegram message
to stay under the 4096-byte limit. Rate-safe: 2s delay between batches.

Lifecycle:
  start_delivery(chat_id) → background task drains queue
  stop_delivery(chat_id)  → cancels the task, remaining jobs stay queued
  is_delivering(chat_id)  → check if delivery is running
"""

import asyncio
from dex.utils.logger import get_logger
from dex.storage.config_engine import get_config

log = get_logger("delivery")

# Active delivery tasks per chat_id
_active: dict[int, asyncio.Task] = {}


def _cfg_int(key: str, default: int) -> int:
    try:
        return int(get_config(key, default))
    except Exception:
        return default


def _cfg_float(key: str, default: float) -> float:
    try:
        return float(get_config(key, default))
    except Exception:
        return default


# Tunable via Supabase configs table — change without restarting the bot.
# delivery:cards_per_message  — cards per Telegram message  (default 5)
# delivery:batch_size         — jobs fetched per DB round   (default 50)
# delivery:batch_delay        — seconds between batches     (default 2.0)
CARDS_PER_MESSAGE: int   = 5    # overridden at runtime via _cfg_int
BATCH_SIZE:        int   = 50
BATCH_DELAY:       float = 2.0


def is_delivering(chat_id: int) -> bool:
    task = _active.get(chat_id)
    return task is not None and not task.done()


def stop_delivery(chat_id: int) -> bool:
    """Cancel delivery for a chat. Returns True if was running."""
    task = _active.pop(chat_id, None)
    if task and not task.done():
        task.cancel()
        log.info("delivery_cancelled", chat_id=chat_id)
        return True
    return False


# Country/city aliases → list of ilike patterns to OR together
_LOCATION_EXPAND: dict[str, list[str]] = {
    "usa":       ["united states", "usa"],
    "us":        ["united states", "usa"],
    "india":     ["india"],
    "uk":        ["united kingdom", "uk", "london", "england"],
    "germany":   ["germany", "deutschland"],
    "canada":    ["canada"],
    "australia": ["australia"],
    "singapore": ["singapore"],
    "europe":    ["europe"],
    "uae":       ["uae", "dubai", "emirates"],
}


def _apply_delivery_filters(query, filters: dict):
    """Add classification filters to a Supabase query object."""
    if filters.get("has_salary"):
        query = query.eq("is_salary", True)
    if filters.get("is_remote"):
        query = query.eq("is_remote", True)
    loc = (filters.get("location") or "").strip().lower()
    if loc and loc != "remote":
        patterns = _LOCATION_EXPAND.get(loc, [loc])
        if len(patterns) == 1:
            query = query.ilike("location", f"%{patterns[0]}%")
        else:
            or_clause = ",".join(f"location.ilike.%{p}%" for p in patterns)
            query = query.or_(or_clause)
    elif loc == "remote":
        query = query.eq("is_remote", True)
    return query


def start_delivery(
    chat_id: int,
    cap: int | None = None,
    filters: dict | None = None,
    ordered_ids: list[str] | None = None,
) -> bool:
    """Start background delivery.

    ordered_ids: if set, deliver exactly these job IDs in this order (LLM-curated).
    filters: fallback column filters when ordered_ids is not used.
    cap: max jobs to deliver (ignored when ordered_ids is set — length is the cap).
    """
    if is_delivering(chat_id):
        return False
    task = asyncio.create_task(
        _drain_queue(chat_id, cap=cap, filters=filters or {}, ordered_ids=ordered_ids)
    )
    _active[chat_id] = task
    task.add_done_callback(lambda _: _active.pop(chat_id, None))
    log.info("delivery_started", chat_id=chat_id, cap=cap,
             filters=filters, curated=bool(ordered_ids))
    return True


async def _drain_queue(
    chat_id: int,
    cap: int | None = None,
    filters: dict | None = None,
    ordered_ids: list[str] | None = None,
):
    """Background loop: pick queued jobs → format → send → mark sent.
    cap: if set, stop after delivering this many jobs total."""
    from dex.storage.supabase_client import get_client
    from dex.agents.reporter import Reporter
    from dex.bot.main import send_to_chat

    client = get_client()
    reporter = Reporter()
    total_sent = 0
    active_filters = filters or {}

    # Ordered mode: LLM-curated IDs take full priority
    pending_ids: list[str] | None = list(ordered_ids) if ordered_ids else None
    remaining_cap = cap if pending_ids is None else None  # cap is implicit in pending_ids length

    try:
        while True:
            cards_per_msg = _cfg_int("delivery:cards_per_message", CARDS_PER_MESSAGE)
            batch_size    = _cfg_int("delivery:batch_size", BATCH_SIZE)
            batch_delay   = _cfg_float("delivery:batch_delay", BATCH_DELAY)

            if pending_ids is not None:
                # --- Ordered / curated delivery ---
                if not pending_ids:
                    break
                batch_ids = pending_ids[:batch_size]
                pending_ids = pending_ids[batch_size:]
                resp = client.table("jobs").select("*").in_("id", batch_ids).execute()
                # Restore LLM-specified order (DB .in_() doesn't guarantee it)
                id_pos = {jid: i for i, jid in enumerate(batch_ids)}
                jobs = sorted(resp.data or [], key=lambda j: id_pos.get(j["id"], 999))
            else:
                # --- Normal filtered delivery ---
                if remaining_cap is not None:
                    if remaining_cap <= 0:
                        break
                    fetch_limit = min(batch_size, remaining_cap)
                else:
                    fetch_limit = batch_size

                q = client.table("jobs").select("*")\
                    .eq("status", "queued")\
                    .order("score", desc=True)
                q = _apply_delivery_filters(q, active_filters)
                resp = q.limit(fetch_limit).execute()
                jobs = resp.data or []

            jobs = resp.data or []
            if not jobs:
                break

            # Format cards and group into messages
            cards = [reporter.format_job_card(j) for j in jobs]

            for i in range(0, len(cards), cards_per_msg):
                group = cards[i:i + cards_per_msg]
                message = "\n\n──────────────────────────────\n\n".join(group)
                try:
                    await send_to_chat(chat_id, message)
                except Exception as e:
                    log.warning("delivery_send_failed", error=str(e)[:200])
                    continue
                await asyncio.sleep(1.5)  # stay under Telegram's ~20 msg/min group limit

            # Mark this batch as sent
            job_ids = [j["id"] for j in jobs]
            try:
                from datetime import datetime
                now = datetime.utcnow().isoformat()
                client.table("jobs").update({"status": "sent", "sent_at": now})\
                    .in_("id", job_ids).execute()
            except Exception as e:
                log.warning("delivery_mark_failed", error=str(e)[:200])

            total_sent += len(jobs)
            if remaining_cap is not None and pending_ids is None:
                remaining_cap -= len(jobs)
            log.info("delivery_batch", sent=len(jobs), total_sent=total_sent)

            await asyncio.sleep(batch_delay)

        # Courtesy ask: check if extras are waiting
        extra_count = await _get_extra_count()

        if total_sent > 0 and extra_count > 0:
            await send_to_chat(chat_id,
                f"Delivered {total_sent} jobs.\n\n"
                f"I have {extra_count} more matching your query — "
                f"reply a number, \"all\", or \"skip\"."
            )
            log.info("delivery_complete_with_extras", chat_id=chat_id,
                     total=total_sent, extras=extra_count)
        elif total_sent > 0:
            await send_to_chat(chat_id, f"All {total_sent} jobs delivered.")
            log.info("delivery_complete", chat_id=chat_id, total=total_sent)
        else:
            log.info("delivery_empty", chat_id=chat_id)

    except asyncio.CancelledError:
        log.info("delivery_task_cancelled", chat_id=chat_id, sent_so_far=total_sent)
        if total_sent > 0:
            try:
                await send_to_chat(chat_id, f"Delivery stopped. {total_sent} jobs sent. Remaining stay in queue.")
            except Exception:
                pass
    except Exception as e:
        log.error("delivery_crash", chat_id=chat_id, error=str(e)[:200])
        try:
            await send_to_chat(chat_id, f"Delivery error: {str(e)[:150]}. Remaining jobs stay in queue — say 'send pending' to retry.")
        except Exception:
            pass


async def get_queue_count() -> int:
    """Count of jobs waiting in the delivery queue."""
    try:
        from dex.storage.supabase_client import get_client
        client = get_client()
        resp = client.table("jobs").select("id", count="exact")\
            .eq("status", "queued").execute()
        return resp.count or 0
    except Exception:
        return 0


async def _get_extra_count() -> int:
    """Count of jobs held as extras (not yet offered to user)."""
    try:
        from dex.storage.supabase_client import get_client
        client = get_client()
        resp = client.table("jobs").select("id", count="exact")\
            .eq("status", "extra").execute()
        return resp.count or 0
    except Exception:
        return 0


async def get_extra_count() -> int:
    """Public alias for extra count."""
    return await _get_extra_count()


async def release_extras(amount: int | None = None) -> int:
    """Promote 'extra' jobs to 'queued' so delivery picks them up.
    amount=None releases all. Returns count released."""
    from dex.storage.supabase_client import get_client
    client = get_client()

    if amount is None or amount <= 0:
        # Release all
        resp = client.table("jobs").select("id", count="exact")\
            .eq("status", "extra").execute()
        count = resp.count or 0
        if count > 0:
            client.table("jobs").update({"status": "queued"})\
                .eq("status", "extra").execute()
        return count
    else:
        # Release top N by score
        resp = client.table("jobs").select("id")\
            .eq("status", "extra")\
            .order("score", desc=True)\
            .limit(amount)\
            .execute()
        ids = [r["id"] for r in (resp.data or [])]
        if ids:
            client.table("jobs").update({"status": "queued"})\
                .in_("id", ids).execute()
        return len(ids)


async def archive_extras() -> int:
    """Archive all extra jobs (user said skip/none)."""
    from dex.storage.supabase_client import get_client
    client = get_client()
    resp = client.table("jobs").select("id", count="exact")\
        .eq("status", "extra").execute()
    count = resp.count or 0
    if count > 0:
        client.table("jobs").update({"status": "archived"})\
            .eq("status", "extra").execute()
    return count
