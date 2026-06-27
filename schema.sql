-- DEX Database Setup
-- Run this ONCE in Supabase SQL Editor before starting DEX for the first time.
-- supabase.com -> your project -> SQL Editor -> paste this -> Run
--
-- After running this, DEX's init_tables() uses exec_sql() to keep the schema
-- up to date automatically on every restart (all statements are idempotent).

-- Step 1: exec_sql helper — lets DEX manage its own schema at runtime
CREATE OR REPLACE FUNCTION exec_sql(sql TEXT)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
BEGIN
  EXECUTE sql;
END;
$$;

-- Step 2: All DEX tables

CREATE TABLE IF NOT EXISTS configs (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    updated_by TEXT DEFAULT 'system'
);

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
    posted_date TIMESTAMPTZ,
    scraped_at TIMESTAMPTZ DEFAULT NOW(),
    sent_at TIMESTAMPTZ,
    hash TEXT UNIQUE NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(score DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_hash ON jobs(hash);

CREATE TABLE IF NOT EXISTS credit_vault (
    id SERIAL PRIMARY KEY,
    service TEXT NOT NULL,
    api_key TEXT NOT NULL,
    label TEXT DEFAULT '',
    credits_remaining FLOAT DEFAULT 0,
    requests_today INTEGER DEFAULT 0,
    tokens_today BIGINT DEFAULT 0,
    errors_today INTEGER DEFAULT 0,
    requests_total BIGINT DEFAULT 0,
    tokens_total BIGINT DEFAULT 0,
    errors_total INTEGER DEFAULT 0,
    last_used_at TIMESTAMPTZ,
    cooldown_until TIMESTAMPTZ,
    is_active BOOLEAN DEFAULT true,
    daily_limit_tokens BIGINT,
    daily_limit_requests INTEGER,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_vault_service ON credit_vault(service, is_active);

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

CREATE TABLE IF NOT EXISTS persona_prompts (
    name TEXT PRIMARY KEY,
    system_prompt TEXT NOT NULL,
    model TEXT NOT NULL,
    provider TEXT NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS cover_letters (
    id SERIAL PRIMARY KEY,
    job_id TEXT REFERENCES jobs(id),
    storage_path TEXT NOT NULL,
    style TEXT DEFAULT 'professional',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS reports (
    id SERIAL PRIMARY KEY,
    report_type TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS chat_history (
    id SERIAL PRIMARY KEY,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_chat_history_created ON chat_history(created_at DESC);

CREATE TABLE IF NOT EXISTS consciousness (
    id INTEGER PRIMARY KEY DEFAULT 1,
    content TEXT NOT NULL DEFAULT '',
    exchange_count INTEGER DEFAULT 0,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Migration block: safe to re-run on existing deployments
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
