# DEX — Demo & Usage Guide

Built by Philip Simon Derock. Zero-cost AI job hunting agent. Telegram interface.

---

## How DEX Thinks

DEX is a **ReAct agent** — not a command bot. Every message enters a Think→Act→Observe loop:

```
You say:  "find me 30 ai healthcare remote jobs"

DEX thinks:
  1. User wants fresh jobs → run pipeline
  2. LLM extracts filters: query="ai healthcare", remote=true, limit=30
  3. Parallel scrape from 19 sources
  4. Normalize → NaN strip, listing URL drop, ad URL drop
  5. Hash dedup + Qdrant vector dedup
  6. LLM relevance filter (llama-4-scout) — drops unrelated listings
  7. Embed (Jina 1024-dim) → save to Supabase + Qdrant
  8. Score top 200 against resume (Cerebras 235B) — skip if no resume
  9. Generate why-fit blurbs (Mistral Large)
  10. Format + send top 25-30 job cards
```

The LLM decides every step. No hardcoded `if/elif` chains.

---

## Job Card Format

Every card shows only fields that have values. Nothing padded or faked.

```
*Senior AI Engineer* — Google DeepMind
Remote | $140k–$180k
Match: ████████░░ 82/100
_My experience building LLM inference systems directly maps to DeepMind's
 need for production-scale model deployment._
Apply: https://careers.google.com/jobs/...
Greenhouse
```

```
*Machine Learning Engineer* — Startup.io
Apply: https://remoteok.com/remote-jobs/...
RemoteOK
```

```
*LLM Engineer (Contract)* — TechCorp
Bangalore, India
Apply: https://docs.google.com/forms/d/...
Google Forms · Easy Apply
```

- Match bar + score shown only when resume is uploaded and scoring is enabled
- Why-fit blurb shown only when resume is uploaded
- `Easy Apply` only on Google Forms and Greenhouse listings
- Source badge always shown

---

## Real Conversation Examples

### Job Search — Scrapes Fresh from Internet

```
find me 50 ai healthcare jobs
give me 20 ai engineer remote jobs
hunt python backend jobs bangalore full time
search ML researcher jobs at YC startups US 150k+
senior data scientist 5+ years experience posted this week
find 30 devops jobs from reddit
search remoteok for senior python engineer remote
find 100 ai engineer jobs
```

### Browse Saved Jobs — Reads from DB (instant, no re-scraping)

```
show saved jobs
send last 100 jobs
show saved 50 remote jobs
send last 30 remoteok jobs
show jobs from last 7 days
what jobs do you have
send pending
```

DEX distinguishes automatically — "find ai jobs" = fresh scrape, "show saved jobs" = DB read.

### Source-Specific Search

```
find 50 AI jobs from reddit
give me 40 ML jobs from greenhouse
search remoteok only for senior backend engineer
get me 30 remote jobs from remoteok
find ML jobs from hackernews
```

### Resume

Upload your CV as a **file attachment** (PDF, DOCX, or TXT) directly in Telegram.
DEX detects it automatically — no command needed. Caption the file with "resume" if the filename doesn't contain "resume" or "cv".

Once uploaded, all scoring and blurbs become personalised to your actual skills.

### Cover Letters

```
cover letter for #a3f2c1
cl for the stripe job
write a letter for #abc123
```

Uses your resume + job description + Mistral Large.

### Reports

```
report daily
report weekly
snapshot
```

### Salary Research

```
salary check senior ML engineer India
what's the pay range for devops aws remote
```

### Mock Interview

```
interview me for #a3f2c1
mock interview for ML engineer
```

3 tough role-specific questions. Reply to each. Feedback after all 3.

### Cold Outreach

```
draft a linkedin dm for #a3f2c1
outreach for this job
```

Returns 3 variants: LinkedIn connection request, LinkedIn DM, Email.

### Mark Applied

```
i applied to #a3f2c1
mark #abc123 as applied
```

### Job Details

```
show job #a3f2c1
details for #abc123
what's this job #a3f2c1
```

Shows full title, company, location, salary, URL, and description for a specific job.

### Export Links

```
export links today
export links this week
export links last 7 days
export links all
export links 2026-04-01:2026-04-15
```

Sends a `.txt` file to Telegram with all job titles + URLs for the period. Useful for bulk review outside the chat.

---

## Runtime Config (no restart needed)

```
set scoring:threshold:min_score to 65
set pipeline:format_top_n to 30
set pipeline:score_top_n to 200
set schedule:frequency to {"hours": 2}
set schedule:default_query to "ML engineer remote India"
set permission_gate:threshold to 50
disable reddit
enable greenhouse
```

Changes take effect within 30 seconds. Persisted to Supabase.

---

## Queue & Delivery

```
send pending          → deliver all queued jobs to Telegram now
stop                  → stop ongoing delivery mid-stream
cancel                → same as stop
clear queue           → archive stale unscored jobs (older than 24h)
```

After every pipeline run, top 25-30 cards are sent immediately. The rest stay as `queued` in DB and can be delivered with `send pending`.

If DEX is busy scraping, sending `stop` or `cancel` aborts it immediately.

---

## Vault / Credits

```
credits
vault
usage
add cerebras key: sk-xxx label:key2
add mistral key: sk-yyy label:backup
```

---

## System

```
status
health
optimize
export xlsx
```

### Reset Targets

```
reset config          → restore all config to defaults
reset keys            → clear all API keys from vault
reset keys:cerebras   → clear only cerebras keys
reset jobs            → delete all jobs from DB + vector store
reset resume          → delete resume from vector store + storage
reset reports         → clear report cache
reset usage           → clear vault usage tracking
reset history         → clear conversation memory
reset all             → everything above except keys
```

---

## Live Status Messages

Before every slow operation DEX sends an italic status update immediately:

```
you:  find 50 AI jobs from reddit
DEX:  _Exhaustive scraping ai engineer across all sources (target: 50)..._
DEX:  _1200 unique new jobs. Running relevance filter..._
DEX:  _Scoring top 200 jobs against your profile..._
[60-120 seconds later]
DEX:  *Pipeline Complete* ...
```

No silent waiting.

---

## Chat Modes

**Direct DM** — all commands work as-is.

**Group** — tag DEX with `@botname <message>`. Results post in the group.

**DM → Group flow:**
```
DM: "search for 30 ml engineer remote jobs and post to the group"
DEX: [scrapes, posts cards in group, confirms in DM]
```

---

## Automated Schedule

| Time | Task |
|---|---|
| 8:00 AM daily | Morning snapshot → Telegram |
| 9:00 PM daily | Daily digest → Telegram |
| Sunday 8:00 PM | Weekly summary → Telegram |
| 1st of month 9:00 AM | Monthly deep-dive → Telegram |
| Every 4h (configurable) | Auto job scan (all active sources) |
| Friday 6:00 PM | Weekly XLSX export → Storage |
| Midnight | Vault daily counter reset |

Scheduled scans post to both DM and group automatically.

---

## Sources (15 active — all run in parallel)

| Source | Method | Cost |
|---|---|---|
| Greenhouse | Public ATS API (200+ companies) | Free |
| RemoteOK | Public JSON feed | Free |
| Himalayas | Public API | Free |
| Remotive | Public API | Free |
| WeWorkRemotely | Public feed | Free |
| HackerNews | Public API (Who's Hiring) | Free |
| DuckDuckGo | DDG search | Free (unlimited) |
| Serper | Google SERP | 2,500 searches free |
| Tavily | AI search | 1,000 credits/month free |
| Reddit | Public JSON API (r/forhire, r/remotejobs, r/hiring) | Free |
| Google Forms | Serper dorks | Free (uses Serper credits) |
| Bluesky | Public API | Free |
| Mastodon | Public API | Free |
| Arbeitnow | Public API | Free |

All sources fail gracefully — one blocked source never stops the rest.

---

## LLM Routing

| Task | Primary | Fallback 1 | Fallback 2 |
|---|---|---|---|
| Intent parse (query extraction) | Cerebras Qwen3-235B | Cloudflare qwen3-30b | Mistral Small |
| Relevance filter | Cloudflare llama-4-scout-17b | Cloudflare llama-3.3-70b | Mistral Small |
| Scoring | Cerebras Qwen3-235B | Mistral Large | Cohere Command-A |
| Blurbs / cover letter | Cerebras Qwen3-235B | Mistral Large | Cohere Command-A |
| Reports | Cerebras Qwen3-235B | Mistral Large | Cohere Command-A |
| Memory / summarize | Cerebras Qwen3-235B | Cloudflare qwen3-30b | Mistral Small |

On 429/5xx: exception raised and router falls back to the next configured provider.
A single active API key per provider is stored and cached dynamically.
If ALL providers fail, regex emergency fallback handles basic intents.

---

## Key Points

- **No LangGraph, no LangChain** — pure async Python
- **ReAct loop** — LLM decides tools, no hardcoded routing
- **Live status** — Telegram update before every slow operation
- **Per-user lock** — no race conditions if you send two messages fast
- **Fail-open** — one source failing never stops other sources
- **Config-driven** — new source = one YAML entry, zero Python changes
- **Admin-only** — all messages rejected unless sender = `ADMIN_CHAT_ID`
- **Memory across sessions** — consciousness doc + semantic facts + chat history
- **Relevance filter** — llama-4-scout drops ~60-70% irrelevant jobs before scoring
- **Idempotent startup** — safe to restart anytime

---

## Quick Start

```bash
git clone <repo> && cd dex-bot
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in all values
venv/bin/python3 -m dex.bot.main
```

Supabase tables and Qdrant collections are created automatically on first startup.
