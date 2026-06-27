# DEX v1 — AGI Job Hunt Telegram Agent

> Everything is a prompt. Every config, persona, format, report — stored in Supabase, changed by message. Zero restarts.

### Identity

| Key | Value |
|-----|-------|
| **Agent Name** | **DEX** |
| **Developer** | **PHILIP SIMON DEROCK** |

DEX is self-aware of its name and creator. When asked "who are you?" or "who made you?", DEX identifies itself by name and credits Philip Simon Derock as its developer. This identity is baked into the system prompt — not configurable by admin commands (the core identity is immutable, even though persona behavior is hot-swappable).

---

## ARCHITECTURE OVERVIEW

```
Telegram (@DEX_bot)
    │
    ├─ Admin tags @DEX or DMs bot
    │
    ▼
Orchestrator (Python, Oracle Cloud ARM VM)
    │
    ├─ Command Router ──► Config Engine (Supabase)
    │                      ├─ system_prompts
    │                      ├─ persona_prompts
    │                      ├─ job_format_template
    │                      ├─ report_templates
    │                      └─ apify_keys + credit_vault
    │
    ├─ Job Pipeline ──► Scraper → Classifier → Scorer → Writer → Reporter
    │                   (Apify)   (Cerebras)   (Cerebras) (Mistral) (Mistral)
    │
    ├─ RAG Engine ──► Jina Embeddings → Qdrant (hybrid search)
    │                 Jina Reranker → final ranking
    │
    └─ Web Search ──► DuckDuckGo + Serper + Tavily + Jina Reader
```

---

## 1. TELEGRAM BOT

| Key | Value |
|-----|-------|
| Bot | `@DEX_bot` via BotFather |
| Mode | Polling on Oracle VM (always-on, no webhook needed) |
| Access | Private group. Admin tags `@DEX` → triggers pipeline. Others read-only. |
| DM | Admin can DM bot directly for config changes, reports, one-off commands |
| Lib | `python-telegram-bot` v21+ |

**Every message to DEX is a potential command.** The bot parses intent first:
- Starts with `Update`, `Set`, `Change` → config mutation
- Starts with `Search`, `Find`, `Hunt` → job pipeline trigger
- Starts with `Report`, `Summary` → report generation
- Starts with `Cover letter for` → on-demand cover letter
- Starts with `Status` → system health, credit balances, job counts
- Anything else → pass to Orchestrator LLM for intent classification

---

## 2. LLM STACK (4 providers, no Google, no Groq, no OpenRouter)

### Provider Matrix

| Provider | Free Limits | RPM/RPS | Role in DEX |
|----------|-------------|---------|-------------|
| **Mistral** | 1B tokens/month, 500K TPM | ~1 RPS (≈60 RPM effective) | **Primary writer.** Cover letters, "why fit" blurbs, reports, persona reasoning. Batch 5-10 jobs per prompt. Access to ALL models: Large, Small, Codestral, Pixtral. Supports native batch inference API. |
| **Cerebras** | 1M tokens/day, 60K TPM | 30 RPM, 14.4K RPD | **Speed layer.** Fast classification, scoring, dedup logic, intent parsing. Models: `llama3.1-8b` (14.4K RPD), `qwen-3-235b` (14.4K RPD), `gpt-oss-120b` (14.4K RPD). 8K context on free. OpenAI-compatible. |
| **Cloudflare Workers AI** | 10K neurons/day | No RPM cap (neuron-gated) | **Small model tasks only.** Use `llama-3.2-1b` (cheapest: 2,457 neurons/M input) or `qwen3-30b-a3b-fp8` (4,625 neurons/M input). NOT for 70B (costs 205K neurons/M output = ~50 calls/day max). |
| **Cohere** | 1K requests/month, 20 RPM | 20 RPM | **Emergency fallback only.** Reserve for edge cases. 1K/month is too small for primary use. |

### LLM Router Logic

```python
class LLMRouter:
    """Cascade: try providers in order, fallback on 429/5xx"""
    
    ROUTES = {
        # Each route: try in order, fallback on 429/5xx/timeout
        "classify":      ["cerebras:llama3.1-8b", "cloudflare:qwen3-30b-a3b", "mistral:mistral-small"],
        "score":         ["cerebras:qwen-3-235b", "mistral:mistral-large", "cohere:command-r-plus"],
        "write_blurb":   ["mistral:mistral-large", "cerebras:qwen-3-235b", "cohere:command-r-plus"],
        "cover_letter":  ["mistral:mistral-large", "cerebras:qwen-3-235b", "cohere:command-r-plus"],
        "report":        ["mistral:mistral-large", "cerebras:qwen-3-235b", "cohere:command-r-plus"],
        "intent_parse":  ["cerebras:llama3.1-8b", "cloudflare:qwen3-30b-a3b", "mistral:mistral-small"],
        "embed":         ["jina:jina-embeddings-v4"],    # no fallback (Jina only)
        "rerank":        ["jina:jina-reranker-v2"],      # no fallback (Jina only)
        "summarize":     ["cloudflare:qwen3-30b-a3b", "cerebras:llama3.1-8b", "mistral:mistral-small"],
        "fallback":      ["cohere:command-r-plus", "mistral:mistral-small"],
    }
```

### Batching Strategy

**Mistral (bottleneck: 1 RPS):** Stuff 5-10 job descriptions into ONE prompt. Ask for structured JSON output with all blurbs/scores. 1 request = 10 jobs processed. Effective throughput: 600 jobs/hour.

**Cerebras (bottleneck: 30 RPM):** Fire 30 parallel classify requests per minute. Each classifies 1 job. 1,800 jobs/hour theoretical max. Use `max_completion_tokens` aggressively to avoid wasting quota.

**Mistral Batch API:** For bulk operations (nightly processing), use Mistral's native batch inference endpoint. Submit hundreds of jobs as JSONL, get results async. Same 1B/month quota applies.

---

## 3. JINA AI (replaces Cloudflare embeddings + Cohere reranker + raw scraping)

| Product | Use in DEX | Free Limit |
|---------|-----------|------------|
| **Reader** (`r.jina.ai`) | Fetch + clean job posting pages → markdown. Prepend `https://r.jina.ai/{url}` | Shared 10M tokens |
| **Embeddings** (`jina-embeddings-v4`) | Generate vectors for Qdrant. 3.8B model, text+image | Shared 10M tokens |
| **Reranker** (`jina-reranker-v2`) | Re-rank job results by resume relevance | Shared 10M tokens |
| **Classifier** | Zero-shot job category classification | Shared 10M tokens |
| **Search** (`s.jina.ai`) | Web search via Reader API | Shared 10M tokens |

**One API key, 10M tokens shared across ALL products. 100 RPM, 100K TPM, 2 concurrent.**

No batch size limit on Embeddings/Reranker — send as many items per request as needed.

After 10M tokens exhausted: rotate to new key OR top up ($50 for 1B tokens). 10M tokens ≈ 15,000-20,000 job reads + embeddings.

---

## 4. WEB SEARCH STACK

| Provider | Free Limit | Best For |
|----------|-----------|----------|
| **DuckDuckGo** (`duckduckgo-search` lib) | Unlimited, no key | Bulk job discovery, Google Jobs aggregation |
| **Serper** | 2,500 searches/month | High-quality Google SERP when DDG fails |
| **Tavily** | 1,000 credits/month | AI-optimized results for RAG, content extraction |
| **Jina Search** (`s.jina.ai`) | Shared 10M tokens | Web search with built-in content extraction |

**Router:** DDG first (free, unlimited) → Jina Search (if content extraction needed) → Serper (if Google-quality needed) → Tavily (if RAG-optimized needed).

Combined: ~4,000+ structured searches/month + unlimited DDG.

---

## 5. JOB SCRAPING (Apify)

### Sources

| Platform | Apify Actor | Notes |
|----------|-------------|-------|
| LinkedIn | `apify/linkedin-jobs-scraper` | Most aggressive anti-bot. Use sparingly. |
| Naukri | Community actors | India market primary |
| Wellfound | `apify/wellfound-scraper` | Startup jobs |
| Indeed | `apify/indeed-scraper` | Global aggregator |
| Internshala | Custom/community | India internships |
| Google Jobs | Via DDG/Serper search | Free, aggregates all boards |
| X (Twitter) | Jina Reader + search | Job posts via keyword search |
| Google Forms | Jina Search + Reader | Hidden job forms discovery |

### Credit Vault System

```sql
-- Supabase table: apify_vault
CREATE TABLE apify_vault (
    id SERIAL PRIMARY KEY,
    api_key TEXT NOT NULL,
    label TEXT,                    -- "primary", "backup1", "backup2"
    credits_remaining FLOAT,      -- tracked internally
    last_synced TIMESTAMP,
    is_active BOOLEAN DEFAULT true,
    created_at TIMESTAMP DEFAULT NOW()
);
```

**Bot tracks credits internally.** After each Apify run, deduct estimated cost from `credits_remaining`. Sync with actual Apify dashboard via API periodically.

not only apify, but also for all the other paid services ,apis, etc. we should have a credit vault system for all of them. and the bot should be able to rotate between them automatically..

the admin can ask for all credits report aport from job reports, how much rps ,rpm,tpm,tps we have used till now (whether per day,  per week, per month)  the agent can daily check and update this by reading the docs ,pricing page of all the services we use..

ex. 1.list all credits vault left
      2.list all credits used
      3.list all credits left per day, per week, per month
      4.list all credits used per day, per week, per month
      5.list all credits left per service
      6.list all credits used per service
      7.list all credits left per service per day, per week, per month
      8.list all credits used per service per day, per week, per month
      etc.. not hard limited to this queries , the agent should be able to answer any query related to credits vault.



**Auto-rotate:** When active key drops below threshold (e.g., $0.50), auto-switch to next key. Alert admin: `"⚠️ Apify key 'primary' low ($0.43). Switched to 'backup1'. Reply with new key to add."`

**Admin can:** `"Add Apify key: apify_api_XXXXX label:backup3"` → inserts into vault instantly.

$5 free credit/month per new Apify account. Budget: ~200-500 scrapes/month depending on actor costs.

### Universal API Key Storage & Smart Usage Tracking

The credit vault isn't just for Apify — it covers **every paid service** (Serper, Tavily, Jina, Cohere, Apify, etc.). The agent continuously tracks RPM, TPM, RPS, and credit spend across all providers internally. When any key approaches its free-tier limit or budget threshold, DEX flags the limit and raises notifications — no manual intervention needed.

**Automatic reminders:** DEX proactively alerts the admin when a key is running low, a provider's free tier is nearly exhausted, or usage is spiking unusually. No need to ask — but the admin can also query anytime (`"credits left for Jina?"`, `"how much Serper used this week?"`).

**Why this works easily:** Since all API calls already pass through the LLM Router and Search Router, usage is metered at the source. The agent simply increments counters per provider per day in Supabase, compares against known free-tier limits, and fires alerts when thresholds are crossed. Swapping or updating the active key is as simple as updating the vault table — all clients read from the same config path.

---

## 6. HYBRID AGENTIC RAG

### Qdrant Cloud (Free: 1GB)

```
Collection: "jobs"
├─ Vector: jina-embeddings-v4 (dense, 1024-dim via `dimensions` param)
├─ Payload filters: source, location, salary_min, posted_date, score, status
├─ Dedup: hash(title + company + source) as point ID
└─ Hybrid search: dense (Jina 1024d) + sparse (BM25 via Qdrant native)
    NOTE: 1024-dim is sufficient — hybrid search compensates for reduced dense dims.
          Saves 4x storage (4KB vs 16KB per vector). ~250K jobs fit in 1GB free tier.

Collection: "resume"  
├─ Vector: resume chunks embedded
└─ Used for: match scoring, cover letter context
```

### RAG Flow

```
1. New job scraped
2. Check Qdrant: exists? (hash dedup) → skip
3. Embed via Jina → store in Qdrant
4. Score via Cerebras: classify(job, resume_context) → 0-100
5. If score > threshold:
   a. Generate "why fit" blurb via Mistral (batched)
   b. Format message via template
   c. Send to Telegram
6. If cover letter requested:
   a. Retrieve resume chunks from Qdrant
   b. Rerank via Jina against job description
   c. Generate cover letter via Mistral
   d. Save as .txt to Supabase Storage
   e. Return download link in Telegram
```

---

## 7. STORAGE

### Supabase (Free: 500MB Postgres + 1GB Storage)

```sql
-- Core tables
configs          -- all prompts, templates, formats (hot-reloadable)
jobs             -- job metadata, scores, status
credit_vault     -- API key storage + caching
usage_tracking   -- API usage metrics + latency logs
reports          -- generated report cache

-- Supabase Storage buckets (RLS-protected: admin email only)
cover-letters/   -- .txt and .pdf files
exports/         -- weekly DEX_Archive.xlsx
resumes/         -- user resume files
```

**Storage Security:** All Supabase Storage buckets are **private** with Row Level Security. Only the admin's email (authenticated via Supabase Auth) can read/download resume, cover letter, and export files. The bot uses a service role key for writes, but public access is fully blocked. RLS policies enforce `auth.email() = '<admin_email>'` on SELECT for all storage objects.

### Qdrant Cloud (Free: 1GB)

```
jobs collection     -- embeddings + payload filters (dedup forever)
resume collection   -- resume chunk embeddings
```

**No Google Cloud. No Google APIs. All storage self-contained.**

---

## 8. PERSONAS (all prompts in Supabase, all changeable by message)

| Persona | Role | LLM | Trigger |
|---------|------|-----|---------|
| **Scout** | Find jobs. Run Apify actors, DDG searches, parse results. | Cerebras 8B | Scheduled + on-demand |
| **Analyst** | Dedup, classify, score against resume. Filter noise. | Cerebras 235B | Every new job batch |
| **Writer** | Cover letters, "why fit" blurbs, tailored messaging. | Mistral Large | On-demand + batch |
| **Reporter** | Format job cards, daily/weekly/monthly summaries. | Mistral Large | Scheduled + on-demand |
| **Optimizer** | Review pipeline performance. Suggest prompt improvements. | Mistral Large | Weekly self-review |
| **Oracle** | Answer career questions, salary insights, market analysis. | Mistral Large | Admin asks |
| **Networker** | Draft DM templates, outreach messages, follow-ups. | Mistral Large | Admin asks |

### Persona Prompt Storage

```sql
-- Supabase: persona_prompts
INSERT INTO persona_prompts (name, system_prompt, model, provider) VALUES
('scout', 'You are Scout, a job discovery agent...', 'llama3.1-8b', 'cerebras'),
('analyst', 'You are Analyst, a dedup and scoring agent...', 'qwen-3-235b', 'cerebras'),
('writer', 'You are Writer, an ATS-optimized cover letter agent...', 'mistral-large', 'mistral');
```

**Change any persona by message:**
```
"Update scout prompt to: You are Scout. Focus only on remote AI/ML roles 
in India and US. Ignore frontend-only positions. Prioritize startups."
```
→ Bot parses → updates `persona_prompts` WHERE name='scout' → next run uses new prompt.

---

## 9. JOB OUTPUT FORMAT (ATS-king, modifiable)

Default template stored in `configs` table, key = `job_format`:

```
**DEX #{job_id}** | **Total: {total_count}** | **Score: {score}%** | **{status}** | **{time_ago}**

**{title}** @ **{company}**
📍 {location} | 💰 {salary} | 🔗 [{source}]({url})
{easy_apply_badge}

**Match:** {key_skills_matched}
**Fit:** {why_perfect_fit}

{cover_letter_link}
⏰ {timestamp}
```

**Change format by message:**
```
"Update job format to: remove salary line, add company size, 
make cover letter link a button"
```
→ Parses → overwrites `configs` WHERE key='job_format' → next job uses new format.

**Cover letters:** Generated on-demand only. Saved as `.txt` to Supabase Storage. Message shows download link only — never inline.

---

## 10. LIVE CONFIG SYSTEM (everything changeable by prompt)

### Config Table Schema

```sql
CREATE TABLE configs (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMP DEFAULT NOW(),
    updated_by TEXT DEFAULT 'system'
);
```

### What's Configurable

| Config Key | Controls | Example Change Command |
|------------|----------|----------------------|
| `job_format` | Telegram message template | `"Set job format to: {title} at {company} - {score}%"` |
| `system_prompt` | Orchestrator brain | `"Update system prompt to focus on backend roles"` |
| `persona:{name}` | Any persona's behavior | `"Update analyst to ignore jobs older than 7 days"` |
| `report:daily` | Daily report template | `"Set daily report to: top 5 jobs only, one message"` |
| `report:weekly` | Weekly summary template | `"Weekly report should include salary trends"` |
| `report:monthly` | Monthly analysis template | `"Monthly report: market snapshot + top 20 jobs"` |
| `scoring:weights` | Score calculation weights | `"Set scoring: skills=40%, location=30%, salary=30%"` |
| `scoring:threshold` | Minimum score to show | `"Only show jobs scoring above 75%"` |
| `sources:active` | Which scrapers to run | `"Disable LinkedIn, enable only Naukri and Wellfound"` |
| `schedule:frequency` | How often to scan | `"Scan every 4 hours instead of 2"` |
| `cover_letter:style` | CL generation prompt | `"Make cover letters more casual, 200 words max"` |
| `resume:active` | Which resume to match against | Upload new resume via DM → stored in Supabase |

### Config Change Flow

```
Admin: "Update scoring threshold to 80%"
  │
  ▼
Intent Parser (Cerebras 8B, fast)
  → Detected: config_update
  → Key: scoring:threshold  
  → Value: {"min_score": 80}
  │
  ▼
Supabase: UPDATE configs SET value='{"min_score":80}' WHERE key='scoring:threshold'
  │
  ▼
Bot: "✅ Scoring threshold updated to 80%. Next batch will use new threshold."
```

---

## 11. REPORTS (one-message, configurable)

| Report | Default Schedule | Content |
|--------|-----------------|---------|
| **Morning Snapshot** | 8:00 AM IST daily | Market overview, trending roles, new postings count |
| **Daily Digest** | 9:00 PM IST daily | Top scored jobs of the day, stats |
| **Weekly Summary** | Sunday 8:00 PM | Week stats, top 10 jobs, salary trends, source breakdown |
| **Monthly Analysis** | 1st of month | Full month stats, market trends, application success rate |

**All reports = one Telegram message.** Generated by Mistral Large with report template from `configs`.

**Change:** `"Make weekly report include cover letter count and top 3 companies hiring"` → done.

### Auto-Export

Weekly: generate `DEX_Archive_{date}.xlsx` with all jobs → upload to Supabase Storage → share link in group.

---

## 12. DEPLOYMENT

### Primary: Oracle Cloud ARM VM (Always Free Forever)

| Resource | Spec |
|----------|------|
| CPU | 4 ARM OCPUs (Ampere A1) |
| RAM | 24 GB |
| Storage | 200 GB block volume |
| Bandwidth | 10 TB/month outbound |
| Cost | $0 forever |
| Sleep? | **Never.** Real VM, not serverless. |

```bash
# Setup
sudo apt update && sudo apt install python3.11 python3-pip -y
pip install python-telegram-bot httpx qdrant-client supabase openpyxl fpdf2 \
    apify-client duckduckgo-search schedule --break-system-packages

# Run as systemd service (survives reboot)
sudo systemctl enable dex-bot
sudo systemctl start dex-bot
```

### Why NOT others

| Platform | Why Not |
|----------|---------|
| Render | Sleeps after 15min. Ping hacks fragile. 750h limit. |
| HF Spaces | Sleeps on inactivity. No background jobs. |
| Vercel/Netlify | Serverless only. No polling, no persistent state. |
| Lightning.ai | GPU-oriented. Not for always-on bots. |
| PythonAnywhere | Free tier blocks outbound HTTP to most domains. |
| Cloudflare Workers | Serverless. Good for webhook proxy, not main host. |

### Env Vars

```env
TELEGRAM_BOT_TOKEN=
SUPABASE_URL=
SUPABASE_KEY=
QDRANT_URL=
QDRANT_API_KEY=
CEREBRAS_API_KEY=
MISTRAL_API_KEY=
CLOUDFLARE_ACCOUNT_ID=
CLOUDFLARE_API_TOKEN=
COHERE_API_KEY=
JINA_API_KEY=
SERPER_API_KEY=
TAVILY_API_KEY=
APIFY_API_KEY=       # active key, rotated by vault system
```

---

## 13. PERMISSION GATES

Before bulk operations:
```
DEX: "🔍 Found 127 new jobs. Process and score all? Reply YES to confirm."
Admin: "YES"
DEX: [processes batch]
```

Threshold configurable: `"Set permission gate to 200 jobs"` or `"Disable permission gate"`.

---

## 14. EXTRA FEATURES

| Feature | How |
|---------|-----|
| **Interview Simulator** | Admin: `"Interview me for {job_id}"` → Mistral runs mock interview loop |
| **Salary Arbitrage** | Oracle persona compares salary data across sources via web search |
| **Resume Evolver** | Optimizer persona suggests resume tweaks based on rejected/low-score patterns |
| **Network DMs** | Networker drafts cold outreach for specific jobs/people |
| **Google Form Hunter** | Jina Search: `"hiring site:docs.google.com/forms"` + niche keywords |
| **Self-Improving** | Optimizer reviews weekly: which prompts got low scores? Suggests rewrites. |
| **Credit Dashboard** | `"Status"` → shows all API credit balances, usage %, projected runway |

---

## 15. API CREDIT BUDGET (monthly projection)

| Provider | Monthly Free | DEX Usage/Month | Runway |
|----------|-------------|-----------------|--------|
| Mistral | 1B tokens | ~50M tokens (batched) | 20 months+ |
| Cerebras | ~30M tokens | ~20M tokens | Comfortable |
| Jina | 10M tokens (one-time) | ~8M tokens/month | ~1.2 months, then rotate or $50 top-up |
| Cloudflare | ~300K neurons/mo | ~100K neurons (small tasks) | Comfortable |
| Cohere | 1K requests | ~50 requests (emergency) | 20 months |
| Serper | 2,500 searches | ~1,500 searches | Comfortable |
| Tavily | 1,000 credits | ~500 credits | Comfortable |
| DDG | Unlimited | Unlimited | ♾️ |
| Apify | $5/month per key | ~$4/month | Rotate keys monthly |
| Qdrant | 1GB | ~100MB/year | 10 years |
| Supabase | 500MB + 1GB storage | ~50MB DB + 200MB files/year | 3+ years |
| Oracle VM | 4 OCPU + 24GB RAM | Always-on bot | ♾️ |

---

## 16. PROJECT STRUCTURE

```
dex/
├── bot/
│   ├── main.py              # Telegram bot + polling loop
│   ├── router.py            # Intent detection + command routing
│   └── handlers/
│       ├── job_commands.py   # Search, hunt, find
│       ├── config_commands.py # Update, set, change
│       ├── report_commands.py # Report, summary, digest
│       └── misc_commands.py   # Status, help, interview
├── agents/
│   ├── orchestrator.py       # Main agent loop
│   ├── scout.py              # Job discovery
│   ├── analyst.py            # Dedup + scoring
│   ├── writer.py             # Cover letters + blurbs
│   ├── reporter.py           # Formatting + reports
│   ├── optimizer.py          # Self-improvement
│   ├── oracle.py             # Career advice
│   └── networker.py          # Outreach drafts
├── llm/
│   ├── router.py             # LLM provider cascade
│   ├── cerebras_client.py
│   ├── mistral_client.py
│   ├── cloudflare_client.py
│   └── cohere_client.py
├── search/
│   ├── ddg.py                # DuckDuckGo
│   ├── serper.py
│   ├── tavily.py
│   └── jina.py               # Reader + Search + Embeddings + Reranker
├── scraping/
│   ├── apify_runner.py       # Actor execution
│   ├── vault.py              # Credit tracking + key caching
│   └── sources/              # Custom hook modules
├── rag/
│   ├── qdrant_client.py      # Vector store operations
│   ├── embedder.py           # Jina embedding pipeline
│   ├── reranker.py           # Jina reranking
│   └── hybrid_search.py      # Dense + sparse fusion
├── storage/
│   ├── supabase_client.py
│   ├── config_engine.py      # Hot-reload configs
│   └── export.py             # XLSX generation
├── utils/
│   ├── formatter.py          # Job card formatting
│   ├── cover_letter.py       # CL generation + PDF/TXT save
│   ├── scheduler.py          # Cron-like job scheduling
│   └── health.py             # Credit monitoring + alerts
├── .env
├── requirements.txt
└── systemd/
    └── dex-bot.service       # Linux service file
```

---

## 17. QUICK START

```bash
# 1. Oracle Cloud ARM VM (Ubuntu 24)
ssh ubuntu@<oracle-vm-ip>

# 2. Clone + install
git clone <repo> && cd dex
pip install -r requirements.txt --break-system-packages

# 3. Configure
cp .env.example .env
# Fill all API keys

# 4. Init Supabase tables
python -m storage.supabase_client --init

# 5. Upload resume
# DM the bot with resume file → auto-stored + embedded

# 6. Run
python -m bot.main

# 7. Daemonize
sudo cp systemd/dex-bot.service /etc/systemd/system/
sudo systemctl enable --now dex-bot
```

---

## 18. PROMPT-TO-ACTION REFERENCE

| What You Say | What DEX Does |
|-------------|---------------|
| `@DEX hunt AI/ML remote India` | Scout runs → Analyst scores → Reporter formats → sends jobs |
| `@DEX update job format to: {title} - {company} - {score}%` | Overwrites template in Supabase |
| `@DEX update scout prompt to: only YC startups` | Updates persona prompt |
| `@DEX cover letter for #1243` | Writer generates CL → saves .txt → returns link |
| `@DEX report weekly` | Reporter generates one-message weekly summary |
| `@DEX set scoring threshold 85` | Updates config, next batch uses 85% cutoff |
| `@DEX disable LinkedIn` | Removes LinkedIn from active sources |
| `@DEX add apify key: apify_api_XXX label:backup2` | Inserts into vault |
| `@DEX status` | Shows all credit balances, job count, health |
| `@DEX interview me for #1243` | Oracle runs mock interview for that job |
| `@DEX network dm for #1243` | Networker drafts cold outreach message |
| `@DEX export xlsx` | Generates DEX_Archive.xlsx → uploads → shares link |
| `@DEX set daily report time 7am` | Updates schedule config |
| `@DEX update cover letter style to casual 200 words` | Updates CL prompt template |
| `@DEX resume update` (+ file attachment) | Replaces resume, re-embeds in Qdrant |
| `@DEX salary check senior ML engineer remote` | Oracle searches + analyzes salary data |
| `@DEX optimize` | Optimizer reviews pipeline, suggests prompt improvements |

---

## 19. LOGGING (rock-solid, pure signal)

### Philosophy

Every log line must answer: **what happened, to what, why, and how long did it take?** No noise, no spam, no "entering function X" clutter. Pure signal.

### Log Levels

| Level | What Gets Logged |
|-------|-----------------|
| **ERROR** | API failures (with provider, status code, response body), unhandled exceptions, credit exhaustion |
| **WARNING** | Rate limit hits (429s), fallback activations, credit thresholds crossed, slow responses (>10s) |
| **INFO** | Job pipeline events (scraped/scored/sent), config changes, report generation, API key updates, admin commands |
| **DEBUG** | Raw API request/response sizes, token counts, embedding dimensions, Qdrant operations |

### Structure

```
logs/
├── dex.log          # Main log — all levels, rotated daily, 30-day retention
├── llm.log          # LLM calls only — provider, model, tokens, latency, fallbacks
├── pipeline.log     # Job pipeline — scrape/classify/score/write/send events
└── credits.log      # Credit usage — every API call cost, running totals
```

All logs are **structured JSON** (one JSON object per line). Fields: `ts`, `level`, `component`, `event`, `details`, `latency_ms`. Parseable by any log viewer.

**Rotation:** 10MB per file, 30 files max. ~300MB total ceiling. Console output: human-readable single-line format (not JSON).

### What Gets Tracked Per LLM Call

```json
{"ts": "...", "level": "INFO", "component": "llm", "event": "call",
 "provider": "cerebras", "model": "llama3.1-8b", "route": "classify",
 "input_tokens": 342, "output_tokens": 58, "latency_ms": 210,
 "fallback": false, "attempt": 1}
```

### What Gets Tracked Per Pipeline Run

```json
{"ts": "...", "level": "INFO", "component": "pipeline", "event": "batch_complete",
 "source": "greenhouse", "jobs_scraped": 47, "jobs_new": 31, "jobs_scored": 31,
 "jobs_above_threshold": 8, "jobs_sent": 8, "total_latency_ms": 14320}
```

---

*Built to run forever on $0. Every piece controllable by a single message.*
