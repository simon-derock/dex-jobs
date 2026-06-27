"""
Live bulk scraping E2E test — 3 real high-volume prompts.

Wires up the actual Telegram bot token so status messages + job cards
are delivered directly to your Telegram chat. Uses ADMIN_CHAT_ID from .env.

Run:
    source venv/bin/activate
    python tests/e2e/test_bulk_live.py

What this verifies:
  1. Exhaustive scraping — no artificial page cap, scrapers run until dry
  2. Per-source yield report — shows scrapped/new/% per source
  3. LLM relevance filter — parallel cascade (cerebras → cloudflare → mistral)
  4. Batch upsert — all new jobs saved as status='queued'
  5. Background delivery — start_delivery() drains queue to Telegram in batches
  6. All 3 prompts go to Telegram as real messages
"""

import sys
import asyncio
import os
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

ADMIN_CHAT_ID = int(os.environ.get("ADMIN_CHAT_ID", "0"))
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")

# ─────────────────────────────────────────────────────────────────────────────
# Wire up real Telegram sender so all status + job cards actually land in chat
# ─────────────────────────────────────────────────────────────────────────────

async def _setup_telegram_bot():
    """Create a minimal Bot instance and wire it into dex.bot.main._bot."""
    if not BOT_TOKEN:
        print("[WARN] No TELEGRAM_BOT_TOKEN — Telegram delivery will be skipped.")
        return None
    from telegram import Bot
    import dex.bot.main as bot_main
    bot = Bot(token=BOT_TOKEN)
    bot_main._bot = bot
    print(f"[OK] Telegram bot wired. ADMIN_CHAT_ID={ADMIN_CHAT_ID}")
    return bot


async def _send_divider(label: str):
    """Send a divider message to Telegram."""
    if not ADMIN_CHAT_ID or not BOT_TOKEN:
        return
    from dex.bot.main import send_to_chat
    await send_to_chat(ADMIN_CHAT_ID, f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n🧪 TEST: {label}\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")


# ─────────────────────────────────────────────────────────────────────────────
# Test prompts — high volume to stress-test exhaustive scraping
# ─────────────────────────────────────────────────────────────────────────────

PROMPTS = [
    ("give me 100 backend engineer remote jobs",    "Backend Engineer x100"),
    ("find 75 machine learning engineer positions", "ML Engineer x75"),
    ("hunt 50 devops engineer jobs",                "DevOps Engineer x50"),
]


async def run_prompt(prompt: str, label: str, chat_id: int) -> dict:
    """Run one prompt through the full orchestrator and collect metrics."""
    from dex.bot.router import route_message

    print(f"\n{'='*70}")
    print(f"PROMPT: {prompt}")
    print(f"{'='*70}")

    await _send_divider(label)

    start = time.monotonic()
    response = await route_message(prompt, chat_id=chat_id)
    elapsed = time.monotonic() - start

    # Parse metrics from pipeline summary line
    metrics = {"prompt": prompt, "elapsed_s": round(elapsed, 1), "response_len": len(response)}

    # Extract Scraped/New/Relevant/Queued from response
    import re
    m = re.search(r"Scraped:\s*(\d+)\s*\|\s*New:\s*(\d+)\s*\|\s*Relevant:\s*(\d+)\s*\|\s*Queued:\s*(\d+)", response)
    if m:
        metrics["scraped"]  = int(m.group(1))
        metrics["new"]      = int(m.group(2))
        metrics["relevant"] = int(m.group(3))
        metrics["queued"]   = int(m.group(4))

    # Extract Yield line
    ym = re.search(r"Yield:\s*(.+)", response)
    if ym:
        metrics["yield_line"] = ym.group(1).strip()

    print(f"\n[METRICS]")
    print(f"  Elapsed:   {metrics['elapsed_s']}s")
    print(f"  Scraped:   {metrics.get('scraped', '?')}")
    print(f"  New:       {metrics.get('new', '?')}")
    print(f"  Relevant:  {metrics.get('relevant', '?')}")
    print(f"  Queued:    {metrics.get('queued', '?')}")
    print(f"  Yield:     {metrics.get('yield_line', '?')}")
    print(f"\n[RESPONSE PREVIEW]\n{response[:2000]}")
    if len(response) > 2000:
        print(f"  ... ({len(response)} chars total)")

    return metrics


async def trigger_delivery(chat_id: int):
    """Start background delivery and wait for it to drain."""
    from dex.bot.delivery import start_delivery, get_queue_count, is_delivering

    count = await get_queue_count()
    if count == 0:
        print("\n[DELIVERY] Queue empty — nothing to deliver.")
        return

    print(f"\n[DELIVERY] Starting delivery of {count} queued jobs to Telegram...")
    started = start_delivery(chat_id)
    if not started:
        print("[DELIVERY] Delivery already running.")
        return

    # Poll until done
    waited = 0
    while is_delivering(chat_id) and waited < 600:
        await asyncio.sleep(5)
        waited += 5
        remaining = await get_queue_count()
        print(f"  [DELIVERY] {waited}s elapsed — {remaining} still queued...")

    final = await get_queue_count()
    print(f"[DELIVERY] Done. {final} jobs remaining in queue (if any = failed sends).")


async def main():
    if not ADMIN_CHAT_ID:
        print("[ERROR] ADMIN_CHAT_ID not set in .env — cannot send Telegram messages.")
        print("  Set ADMIN_CHAT_ID=<your_telegram_user_id> in .env and retry.")
        sys.exit(1)

    # Init LLM providers
    from dex.llm import init_providers
    init_providers()

    # Wire Telegram bot
    await _setup_telegram_bot()

    # Run all 3 prompts sequentially (each scrapes, filters, saves, queues)
    all_metrics = []
    for prompt, label in PROMPTS:
        try:
            m = await run_prompt(prompt, label, chat_id=ADMIN_CHAT_ID)
            all_metrics.append(m)
        except Exception as e:
            print(f"\n[ERROR] Prompt '{prompt}' failed: {e}")
            import traceback
            traceback.print_exc()

    # Final summary table
    print(f"\n\n{'='*70}")
    print("FINAL SUMMARY")
    print(f"{'='*70}")
    print(f"{'PROMPT':<45} {'TIME':>6} {'SCRAPED':>8} {'NEW':>6} {'RELEV':>6} {'QUEUED':>7}")
    print("-" * 80)
    total_scraped = total_new = total_relevant = total_queued = 0
    for m in all_metrics:
        s  = m.get('scraped', 0)
        n  = m.get('new', 0)
        r  = m.get('relevant', 0)
        q  = m.get('queued', 0)
        total_scraped   += s
        total_new       += n
        total_relevant  += r
        total_queued    += q
        print(f"{m['prompt'][:44]:<45} {m['elapsed_s']:>5}s {s:>8} {n:>6} {r:>6} {q:>7}")
    print("-" * 80)
    print(f"{'TOTAL':<45} {'':>6} {total_scraped:>8} {total_new:>6} {total_relevant:>6} {total_queued:>7}")

    # Now drain the queue — deliver ALL to Telegram
    print(f"\n[DELIVERY] Draining {total_queued} queued jobs to Telegram...")
    await trigger_delivery(ADMIN_CHAT_ID)

    print("\n[DONE] Live bulk test complete.")


if __name__ == "__main__":
    asyncio.run(main())
