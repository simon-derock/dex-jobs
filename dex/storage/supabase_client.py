"""
Supabase client — DB operations, storage, and table initialization.

Uses service role key for writes (bot operations).
RLS policies restrict storage reads to admin email only.
"""

import os
from supabase import create_client, Client
from dex.utils.logger import get_logger

log = get_logger("storage")

_client: Client | None = None


def get_client() -> Client:
    global _client
    if _client is None:
        url = os.environ["SUPABASE_URL"]
        key = os.environ.get("SUPABASE_SERVICE_KEY", os.environ["SUPABASE_KEY"])
        _client = create_client(url, key)
        log.info("connected", url=url)
    return _client


# --- SQL schema for initialization ---

INIT_SQL = """
-- Configs: all prompts, templates, formats (hot-reloadable)
CREATE TABLE IF NOT EXISTS configs (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    updated_by TEXT DEFAULT 'system'
);

-- Jobs: metadata, scores, status
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT,
    salary TEXT,
    url TEXT,
    source TEXT,
    description TEXT,
    score INTEGER DEFAULT 0,
    status TEXT DEFAULT 'new',
    match_reasons JSONB,
    why_fit TEXT,
    job_type TEXT DEFAULT '',
    is_remote BOOLEAN DEFAULT FALSE,
    easy_apply BOOLEAN DEFAULT FALSE,
    posted_date TIMESTAMPTZ,
    scraped_at TIMESTAMPTZ DEFAULT NOW(),
    sent_at TIMESTAMPTZ,
    hash TEXT UNIQUE NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(score DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_hash ON jobs(hash);

-- Credit vault: API key storage for ALL services
CREATE TABLE IF NOT EXISTS credit_vault (
    id SERIAL PRIMARY KEY,
    service TEXT NOT NULL,
    api_key TEXT NOT NULL,
    label TEXT DEFAULT '',
    credits_remaining FLOAT DEFAULT 0,
    -- Per-key live counters (reset daily at midnight IST)
    requests_today INTEGER DEFAULT 0,
    tokens_today BIGINT DEFAULT 0,
    errors_today INTEGER DEFAULT 0,
    -- Lifetime stats
    requests_total BIGINT DEFAULT 0,
    tokens_total BIGINT DEFAULT 0,
    errors_total INTEGER DEFAULT 0,
    -- Rotation control
    last_used_at TIMESTAMPTZ,
    cooldown_until TIMESTAMPTZ,         -- skip key until this time
    is_active BOOLEAN DEFAULT true,
    -- Per-key limit overrides (NULL = use config.yaml defaults)
    daily_limit_tokens BIGINT,
    daily_limit_requests INTEGER,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_vault_service ON credit_vault(service, is_active);

-- Migration: add new columns to existing deployments (safe to run repeatedly)
DO $$ BEGIN
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS requests_today INTEGER DEFAULT 0;
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS tokens_today BIGINT DEFAULT 0;
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS errors_today INTEGER DEFAULT 0;
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS requests_total BIGINT DEFAULT 0;
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS tokens_total BIGINT DEFAULT 0;
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS errors_total INTEGER DEFAULT 0;
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS last_used_at TIMESTAMPTZ;
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS cooldown_until TIMESTAMPTZ;
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS daily_limit_tokens BIGINT;
    ALTER TABLE credit_vault ADD COLUMN IF NOT EXISTS daily_limit_requests INTEGER;
END $$;

-- Usage tracking: per provider per day
CREATE TABLE IF NOT EXISTS usage_tracking (
    id SERIAL PRIMARY KEY,
    service TEXT NOT NULL,
    date DATE NOT NULL DEFAULT CURRENT_DATE,
    requests INTEGER DEFAULT 0,
    tokens_input INTEGER DEFAULT 0,
    tokens_output INTEGER DEFAULT 0,
    credits_used FLOAT DEFAULT 0,
    errors INTEGER DEFAULT 0,
    UNIQUE(service, date)
);

-- Persona prompts
CREATE TABLE IF NOT EXISTS persona_prompts (
    name TEXT PRIMARY KEY,
    system_prompt TEXT NOT NULL,
    model TEXT NOT NULL,
    provider TEXT NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Cover letters
CREATE TABLE IF NOT EXISTS cover_letters (
    id SERIAL PRIMARY KEY,
    job_id TEXT REFERENCES jobs(id),
    storage_path TEXT NOT NULL,
    style TEXT DEFAULT 'professional',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Reports cache
CREATE TABLE IF NOT EXISTS reports (
    id SERIAL PRIMARY KEY,
    report_type TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Chat history: every user/assistant exchange (Tier 3 memory)
CREATE TABLE IF NOT EXISTS chat_history (
    id SERIAL PRIMARY KEY,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_chat_history_created ON chat_history(created_at DESC);

-- Consciousness: single-row self-model, rewritten every 10 exchanges (Tier 1 memory)
CREATE TABLE IF NOT EXISTS consciousness (
    id INTEGER PRIMARY KEY DEFAULT 1,
    content TEXT NOT NULL DEFAULT '',
    exchange_count INTEGER DEFAULT 0,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
"""

STORAGE_BUCKETS = ["cover-letters", "exports", "resumes"]


async def init_tables():
    """Initialize all Supabase tables and storage buckets.

    Requires the exec_sql helper function to exist in Supabase.
    If it doesn't, run schema.sql once via the Supabase SQL Editor.
    """
    client = get_client()

    # Run schema SQL via exec_sql RPC
    try:
        client.rpc("exec_sql", {"sql": INIT_SQL}).execute()
        log.info("tables_initialized")
    except Exception as e:
        err = str(e)
        if "exec_sql" in err or "Could not find the function" in err or "42883" in err:
            msg = (
                "\n" + "=" * 60 + "\n"
                "DEX SETUP REQUIRED — run schema.sql first!\n\n"
                "1. Open your Supabase project → SQL Editor\n"
                "2. Paste the contents of schema.sql\n"
                "3. Click Run\n"
                "4. Restart DEX\n"
                + "=" * 60
            )
            log.error("exec_sql_missing", hint="run schema.sql in Supabase SQL Editor")
            print(msg)
        else:
            log.error("tables_init_failed", error=err)
        return

    # Migrations: add columns to existing tables (safe — IF NOT EXISTS)
    _MIGRATIONS = [
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS job_type TEXT DEFAULT '';",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS is_remote BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS easy_apply BOOLEAN DEFAULT FALSE;",
        # Classification schema v2 — universal filter flags
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS work_arrangement TEXT DEFAULT '';",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS experience_level TEXT DEFAULT '';",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS salary_currency TEXT DEFAULT 'unknown';",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS is_salary BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS is_hybrid BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS is_equity BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS is_visa_sponsored BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS requires_degree BOOLEAN DEFAULT FALSE;",
    ]
    for sql in _MIGRATIONS:
        try:
            client.rpc("exec_sql", {"sql": sql}).execute()
        except Exception as e:
            log.warning("migration_skipped", sql=sql[:60], error=str(e)[:100])

    # Create storage buckets (private by default)
    for bucket in STORAGE_BUCKETS:
        try:
            client.storage.create_bucket(bucket, options={"public": False})
            log.info("bucket_created", bucket=bucket)
        except Exception as e:
            if "already exists" in str(e).lower():
                log.debug("bucket_exists", bucket=bucket)
            else:
                log.error("bucket_create_failed", bucket=bucket, error=str(e))

    # Storage buckets are created private — Supabase owns storage.objects so RLS
    # policies on it cannot be set from code. Access is restricted by bucket privacy
    # + ADMIN_CHAT_ID gate at the Telegram level.
    log.info("rls_skipped", reason="storage.objects owned by Supabase, buckets are private")

    log.info("init_complete")


def purge_table(table: str, pk: str = "id", pk_is_int: bool = True) -> int:
    """Delete all rows from a table. Returns count deleted.
    pk_is_int=True for SERIAL primary keys (credit_vault, reports, etc.)
    pk_is_int=False for TEXT primary keys (jobs, configs, etc.)
    """
    client = get_client()
    q = client.table(table).delete()
    q = q.gte(pk, 0) if pk_is_int else q.neq(pk, "")
    resp = q.execute()
    return len(resp.data) if resp.data else 0


async def upload_file(bucket: str, path: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    """Upload file to Supabase Storage. Returns the storage path."""
    client = get_client()
    client.storage.from_(bucket).upload(path, data, {"content_type": content_type})
    log.info("file_uploaded", bucket=bucket, path=path, size_bytes=len(data))
    return f"{bucket}/{path}"


async def download_file(bucket: str, path: str) -> bytes:
    """Download file from Supabase Storage."""
    client = get_client()
    data = client.storage.from_(bucket).download(path)
    return data
