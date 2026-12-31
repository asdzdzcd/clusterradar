-- ClusterRadar schema. Idempotent: safe to run on every deploy (python -m app.migrate).

create extension if not exists pgcrypto;
create extension if not exists vector;

create table if not exists companies (
    id uuid primary key default gen_random_uuid(),
    cik text not null unique,
    ticker text not null default '',
    name text not null,
    source text not null default 'edgar' check (source in ('edgar', 'demo')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists companies_ticker_idx on companies (ticker);

create table if not exists insiders (
    id uuid primary key default gen_random_uuid(),
    cik text not null unique,
    name text not null,
    created_at timestamptz not null default now()
);

create table if not exists filings (
    id uuid primary key default gen_random_uuid(),
    accession_number text not null unique,
    company_id uuid not null references companies (id) on delete cascade,
    insider_id uuid not null references insiders (id) on delete cascade,
    form_type text not null check (form_type in ('4', '4/A')),
    filed_at date not null,
    period_of_report date,
    source_url text,
    source text not null default 'edgar' check (source in ('edgar', 'demo')),
    created_at timestamptz not null default now()
);
create index if not exists filings_company_filed_idx on filings (company_id, filed_at);
create index if not exists filings_owner_period_idx on filings (company_id, insider_id, period_of_report);

create table if not exists transactions (
    id uuid primary key default gen_random_uuid(),
    filing_id uuid not null references filings (id) on delete cascade,
    row_index integer not null,
    company_id uuid not null references companies (id) on delete cascade,
    insider_id uuid not null references insiders (id) on delete cascade,
    accession_number text not null,
    transaction_date date not null,
    security_title text not null,
    transaction_code text not null,
    acquired_disposed text not null check (acquired_disposed in ('A', 'D')),
    shares numeric(22, 4) not null,
    price numeric(22, 4),
    value numeric(22, 2),
    shares_owned_after numeric(22, 4),
    direct_ownership boolean not null default true,
    is_derivative boolean not null default false,
    is_director boolean not null default false,
    is_officer boolean not null default false,
    is_ten_percent_owner boolean not null default false,
    officer_title text,
    planned_trade boolean not null default false,  -- Rule 10b5-1 checkbox on the filing
    superseded boolean not null default false,     -- replaced by a later Form 4/A
    source text not null default 'edgar' check (source in ('edgar', 'demo')),
    created_at timestamptz not null default now(),
    unique (filing_id, row_index)
);
create index if not exists transactions_company_date_idx on transactions (company_id, transaction_date);
create index if not exists transactions_purchase_idx on transactions (transaction_date)
    where transaction_code = 'P' and acquired_disposed = 'A' and not is_derivative and not superseded;

create table if not exists clusters (
    id uuid primary key default gen_random_uuid(),
    company_id uuid not null references companies (id) on delete cascade,
    cluster_key text not null unique,
    window_start date not null,
    window_end date not null,
    insider_count integer not null,
    transaction_count integer not null,
    total_value numeric(22, 2) not null,
    total_shares numeric(22, 4) not null,
    score integer not null check (score between 0 and 100),
    status text not null default 'active' check (status in ('active', 'dismissed', 'expired')),
    rule_version text not null,
    is_demo boolean not null default false,
    first_detected_at timestamptz not null default now(),
    last_evaluated_at timestamptz not null default now(),
    alerted_at timestamptz
);
create index if not exists clusters_company_status_idx on clusters (company_id, status);
create index if not exists clusters_window_end_idx on clusters (window_end);

create table if not exists cluster_insiders (
    cluster_id uuid not null references clusters (id) on delete cascade,
    insider_id uuid not null references insiders (id) on delete cascade,
    name text not null,
    officer_title text,
    is_director boolean not null,
    is_officer boolean not null,
    transaction_count integer not null,
    total_value numeric(22, 2) not null,
    primary key (cluster_id, insider_id)
);

create table if not exists cluster_transactions (
    cluster_id uuid not null references clusters (id) on delete cascade,
    transaction_id uuid not null references transactions (id) on delete cascade,
    primary key (cluster_id, transaction_id)
);

create table if not exists alerts (
    id uuid primary key default gen_random_uuid(),
    cluster_id uuid references clusters (id) on delete cascade,
    channel text not null check (channel in ('in-app', 'sns')),
    status text not null check (status in ('delivered', 'sent', 'skipped', 'failed')),
    destination text,
    subject text not null,
    body text not null,
    error text,
    created_at timestamptz not null default now(),
    sent_at timestamptz
);
create index if not exists alerts_created_idx on alerts (created_at desc);

create table if not exists ingestion_runs (
    id uuid primary key default gen_random_uuid(),
    trigger text not null default 'schedule' check (trigger in ('schedule', 'manual')),
    status text not null default 'queued'
        check (status in ('queued', 'running', 'success', 'partial', 'failed', 'skipped')),
    started_at timestamptz not null default now(),
    finished_at timestamptz,
    days_scanned integer not null default 0,
    filings_seen integer not null default 0,
    filings_ingested integer not null default 0,
    transactions_inserted integer not null default 0,
    clusters_detected integer not null default 0,
    error_message text
);
create index if not exists ingestion_runs_started_idx on ingestion_runs (started_at desc);

-- One row per EDGAR daily index file, so a run can resume where the last one stopped.
create table if not exists index_days (
    day date primary key,
    status text not null check (status in ('partial', 'complete', 'no_index')),
    filings_total integer not null default 0,
    updated_at timestamptz not null default now()
);

-- Filings that could not be parsed; retried up to 3 times, then left for inspection.
create table if not exists filing_errors (
    accession_number text primary key,
    error text not null,
    attempts integer not null default 1,
    last_attempt_at timestamptz not null default now()
);

create table if not exists radar_settings (
    id text primary key default 'default' check (id = 'default'),
    min_insiders integer not null default 3 check (min_insiders between 2 and 10),
    window_days integer not null default 10 check (window_days between 2 and 60),
    lookback_days integer not null default 180 check (lookback_days between 30 and 730),
    min_transaction_value integer not null default 10000 check (min_transaction_value >= 0),
    exclude_planned_trades boolean not null default true,
    alert_email text,
    alerts_enabled boolean not null default true,
    demo_initialized boolean not null default false,
    updated_at timestamptz not null default now()
);
insert into radar_settings (id) values ('default') on conflict do nothing;

-- Filing text for search: Form 4 notes, and the 8-K, 10-Q and 10-K filings around each cluster.
alter table companies add column if not exists documents_checked_at timestamptz; -- everything found was stored
alter table companies add column if not exists documents_tried_at timestamptz;

create table if not exists documents (
    id uuid primary key default gen_random_uuid(),
    company_id uuid not null references companies (id) on delete cascade,
    accession_number text not null unique,
    form_type text not null,
    filed_at date not null,
    source_url text not null,
    created_at timestamptz not null default now()
);
-- Kept outside the table so that a longer list also reaches existing databases.
alter table documents drop constraint if exists documents_form_type_check;
alter table documents add constraint documents_form_type_check
    check (form_type in ('4', '4/A', '8-K', '8-K/A', '10-Q', '10-Q/A', '10-K', '10-K/A'));
create index if not exists documents_company_filed_idx on documents (company_id, filed_at);

-- No vector index: searches are limited to one company, so an exact scan stays small.
create table if not exists chunks (
    id uuid primary key default gen_random_uuid(),
    document_id uuid not null references documents (id) on delete cascade,
    company_id uuid not null references companies (id) on delete cascade,
    chunk_index integer not null,
    section text not null default '',
    content text not null,
    embedding vector(1024),
    embedding_model text,
    search tsvector generated always as (to_tsvector('english', section || ' ' || content)) stored,
    unique (document_id, chunk_index)
);
create index if not exists chunks_company_idx on chunks (company_id);
create index if not exists chunks_search_idx on chunks using gin (search);

-- Questions about a cluster, answered by app/agent.py. They outlive their cluster (set null, not
-- cascade), so that deleting a cluster never gives anyone their daily questions back.
create table if not exists questions (
    id uuid primary key default gen_random_uuid(),
    user_sub text not null,
    cluster_id uuid references clusters (id) on delete set null,
    question text not null,
    status text not null default 'queued' check (status in ('queued', 'running', 'answered', 'failed')),
    answer jsonb,     -- [{"text": "...", "citations": [1, 2]}]
    citations jsonb,  -- [{"number": 1, "title": "...", "url": "https://www.sec.gov/...", "quote": "..."}]
    error text,
    model text,
    input_tokens integer not null default 0,
    output_tokens integer not null default 0,
    cache_read_tokens integer not null default 0,
    cache_write_tokens integer not null default 0,
    cost_usd numeric(10, 6),  -- null when the price is not known
    latency_ms integer,
    created_at timestamptz not null default now(),
    started_at timestamptz,
    finished_at timestamptz
);
create index if not exists questions_user_created_idx on questions (user_sub, created_at desc);

-- One row per tool call, so every answer can be traced.
create table if not exists question_steps (
    id bigint generated always as identity primary key,
    question_id uuid not null references questions (id) on delete cascade,
    tool text not null,
    input jsonb not null,
    results integer not null default 0,
    error text,
    duration_ms integer not null,
    created_at timestamptz not null default now()
);
create index if not exists question_steps_question_idx on question_steps (question_id, id);
