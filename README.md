# DEX: Intelligent & Autonomous Job Discovery Engine

> A Telegram-first autonomous agent that turns natural-language job requests into ranked, resume-aware opportunities.

<p align="center">
  <img src="dex.png" alt="DEX finding and ranking remote AI engineer jobs in Telegram" width="702">
</p>

DEX searches public APIs, RSS feeds, job boards, and search engines; removes duplicates; filters listings for relevance; ranks them against your resume; and delivers the results in Telegram. It uses a custom ReAct (Reasoning and Acting) loop, multi-tier memory, semantic vector search, and provider-level LLM fallback.

## ✨ What DEX Does

- Searches 15 public job sources in parallel.
- Normalizes and deduplicates listings before storing them.
- Filters opportunities for semantic relevance to the request.
- Matches roles against resume context with vector search.
- Streams live pipeline progress and ranked job cards to Telegram.
- Generates reports, spreadsheets, cover letters, outreach drafts, and interview practice.
- Fails over between LLM providers when a route is unavailable.

### Example Workflow

Send DEX a natural-language request:

```text
@dex_ai_bot find 50 ai engineer remote jobs sort by salary
```

In the sample run shown above, DEX:

```text
Scraped 1,719 raw listings
Deduplicated them to 565 unique jobs
Selected 174 relevant opportunities
Generated summaries for the top 50 results
```

DEX is built from scratch without LangGraph, LangChain, or CrewAI, keeping the orchestration loop explicit and lightweight.

---

## 🏗️ Architecture Overview

```
                                ┌────────────────────────┐
                                │   Telegram Interface   │
                                └───────────┬────────────┘
                                            │
                                            ▼
                                ┌────────────────────────┐
                                │   Orchestrator Loop    │◄──────┐
                                └───────────┬────────────┘       │ (Observe)
                                            │ (Think)            │
                                            ▼                    │
                                ┌────────────────────────┐       │
                                │   LLM Decision Engine  │       │
                                └───────────┬────────────┘       │
                                            │ (Act)              │
                                            ▼                    │
                                ┌────────────────────────┐       │
                                │      ReAct Tools       ├───────┘
                                └────────────────────────┘
```

The Orchestrator implements a pure ReAct agent loop. There are no hardcoded flow paths. The LLM parses user intents, selects from a suite of 20 tools, observes execution outputs, and reasons about the next steps dynamically. Live progress is communicated to the user in real-time.

### 🌟 Key Design Pillars
* **Zero Abstraction Tax**: Avoids wrapping libraries to minimize latency and token overhead.
* **LLM-Driven Flow**: Logic is guided by model reasoning, avoiding rigid conditional branches.
* **Resilient LLM Routing**: Implements provider-level failover (e.g., Cerebras → Mistral → Cohere) using a single API key per provider.
* **Multi-Tier Memory**: Uses a 3-tier memory model combining short-term sliding context, semantic long-term memory (Qdrant), and consciousness summary files.
* **Asynchronous Execution**: Fully asynchronous pipeline leveraging `asyncio.gather` for parallel source discovery.

---

## 🤖 Agents & Roles

| Agent | Purpose | Primary Route |
|---|---|---|
| **Orchestrator** | Coordinates ReAct loop, manages sliding window history, and issues live status updates | `intent_parse` |
| **Scout** | Manages job pipeline execution and initial source curation | `classify` |
| **Analyst** | Performs semantic matching and scores jobs against the user's resume | `score` |
| **Writer** | Generates tailor-made cover letters and outreach drafts | `cover_letter` |
| **Reporter** | Formats job cards and compiles structured daily/weekly/monthly reports | `report` |
| **Oracle** | Researches salary benchmarks and conducts interactive mock interviews | `score` |
| **Optimizer** | Executes self-reviews, aggregates yield metrics, and optimizes parameters | `report` |

---

## 🛠️ ReAct Tools (20 Available)

The ReAct loop invokes these tools dynamically by passing structured JSON parameters. All tools respond with a text observation string.

| Tool | Description |
|---|---|
| `search` | Dispatches parallel discovery across 15 public sources |
| `get_db` | Queries local job database in Supabase |
| `status` | Updates live execution state to Telegram |
| `send` | Delivers messages or documents to chats/channels |
| `get_resume` | Retrieves semantic resume chunks from vector memory |
| `web_search` | Runs DuckDuckGo or Serper search queries |
| `cover_letter` | Drafts a personalized cover letter for a job opening |
| `get_credits` | Generates active API key status report |
| `get_health` | Checks database connections and API latencies |
| `reset` | Safe teardown and reset of configurations, jobs, or history |
| `add_key` | Registers a single API provider key |
| `update_config` | Hot-reloads runtime parameters |
| `mark_applied` | Flags a database job card as applied |
| `get_job` | Views complete metadata for a job by its hash ID |
| `export_xlsx` | Compiles discovered listings into an Excel workbook |
| `interview` | Starts a mock interview session for a target role |
| `salary_check` | Analyzes market compensation trends |
| `outreach` | Drafts outreach communications (email/messages) |
| `report` | Formats and compiles cron reports |
| `optimize` | Evaluates system performance and yield |

---

## 🔗 Resilient LLM Routing & Provider Fallback

To ensure maximum availability, DEX routes LLM requests dynamically. If a provider experiences a rate limit (429), timeout, or server error (5xx), the router catches the exception and immediately falls back to the next provider in the route.

```
                    [intent_parse]
                           │
             ┌─────────────┼─────────────┐
             ▼             ▼             ▼
          Cerebras      Mistral      Cloudflare
          (Primary)    (Fallback)    (Emergency)
```

### Route Definitions
```yaml
intent_parse:  cerebras:qwen-3-235b  -> mistral:mistral-small-latest    -> cloudflare:qwen3-30b-a3b
classify:      cloudflare:llama-4    -> cloudflare:llama-3.3-70b        -> mistral:mistral-small-latest
score:         cerebras:qwen-3-235b  -> mistral:mistral-large-latest    -> cohere:command-a-03-2025
cover_letter:  cerebras:qwen-3-235b  -> mistral:mistral-large-latest    -> cohere:command-a-03-2025
report:        cerebras:qwen-3-235b  -> mistral:mistral-large-latest    -> cohere:command-a-03-2025
summarize:     cerebras:qwen-3-235b  -> mistral:mistral-small-latest    -> cloudflare:qwen3-30b-a3b
fallback:      cohere:command-a-03-2025 -> mistral:mistral-small-latest
```

---

## 🔍 Job Search & Ingestion Pipeline

DEX runs parallel scraping, cleaning, deduplication, semantic relevance filtering, and embedding processes in a unified pipeline.

```
 User Query
   │
   ▼
 LLM Filter Extraction
   │
   ▼
 Parallel API & RSS Retrieval (15 sources)
   │
   ▼
 Normalization & Cleaning
   │
   ▼
 Hash & Vector Deduplication
   │
   ▼
 LLM Curation (Relevance Pre-Filter)
   │
   ▼
 Jina Embeddings (1024-dim) & Qdrant Upsert
   │
   ▼
 Telegram Formatting (XLSX Exportable)
```

### 🌐 Compliant Search Sources
DEX relies exclusively on public feeds, official APIs, and search engine indices:
1. **Google Jobs / Serper**: Google search job listings index.
2. **DuckDuckGo**: Anonymous search engine queries.
3. **Greenhouse**: Public career API endpoint (no authentication needed).
4. **Himalayas / Remotive / RemoteOK**: Startup and remote job boards public feeds.
5. **WeWorkRemotely**: Public RSS syndication.
6. **Hacker News**: Monthly hiring thread index queries via Algolia.
7. **Reddit / BlueSky / Mastodon**: Curation of public social posts referencing hiring.
8. **Google Forms**: Curation of public intake forms for hiring.

---

## 📂 Project Directory Structure

```
dex/
  ├── agents/
  │   ├── base.py            # Base agent implementation and identity
  │   ├── orchestrator.py    # ReAct agent loop and state locking
  │   ├── tools.py           # ReAct tool definitions
  │   ├── pipeline.py        # Discovery pipeline logic (Scrape -> Embed -> Save)
  │   ├── scout.py           # Noise reduction and dedup
  │   ├── analyst.py         # Resume scoring
  │   ├── writer.py          # Cover letter generation
  │   ├── reporter.py        # Report generation and Excel formatting
  │   └── oracle.py          # Career advice & mock interviews
  ├── llm/
  │   ├── router.py          # Provider-level fallback and usage tracking
  │   ├── cerebras_client.py # Cerebras API client
  │   ├── mistral_client.py  # Mistral API client
  │   ├── cloudflare_client.py # Cloudflare Workers AI client
  │   └── cohere_client.py   # Cohere API client
  ├── search/
  │   ├── query_engine.py    # LLM query expansion and filter builder
  │   ├── ddg.py             # DuckDuckGo search helper
  │   ├── serper.py          # Serper Google Search client
  │   ├── tavily.py          # Tavily AI Search client
  │   └── reddit.py          # Reddit feed discovery
  ├── scraping/
  │   └── vault.py           # Single-key provider vault
  ├── rag/
  │   ├── embedder.py        # Jina AI vector embeddings (v3)
  │   ├── qdrant_client.py   # Qdrant DB interface
  │   └── resume.py          # Resume document processing
  ├── storage/
  │   ├── supabase_client.py # Supabase schema initializer and wrapper
  │   ├── config_engine.py   # Runtime configs engine
  │   └── export.py          # Excel workbook builder
  ├── utils/
  │   ├── normalizer.py      # Title/URL cleaning utilities
  │   ├── logger.py          # Structured JSON logging
  │   └── health.py          # Subsystem latency monitor
  └── bot/
      ├── main.py            # Telegram bot loader
      └── router.py          # Message handling router
```

---

## 🚀 Setup & Installation

### Prerequisite Subsystems
1. **Supabase Database**: Initialize a new project and execute `schema.sql`.
2. **Qdrant Vector DB**: Obtain a free cluster instance and API key.
3. **Telegram Bot**: Request a bot token from `@BotFather`.

### Installation
```bash
git clone https://github.com/simon-derock/dex-jobs.git && cd dex-jobs
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Configure `.env` with your API keys and configuration parameters:
```env
TELEGRAM_BOT_TOKEN="your_telegram_bot_token"
ADMIN_CHAT_ID="your_telegram_chat_id"

SUPABASE_URL="your_supabase_url"
SUPABASE_SERVICE_KEY="your_supabase_service_role_key"

QDRANT_URL="your_qdrant_url"
QDRANT_API_KEY="your_qdrant_api_key"

# Single Key per Provider
CEREBRAS_API_KEY="your_key"
MISTRAL_API_KEY="your_key"
COHERE_API_KEY="your_key"
JINA_API_KEY="your_key"
SERPER_API_KEY="your_key"
TAVILY_API_KEY="your_key"
```

### Running the Agent
```bash
bash start.sh
```
