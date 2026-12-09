-- 0001: core tables.
--
-- Plain Postgres 13+ / Supabase-compatible; no Supabase-only constructs.
-- The three application roles are created in 0003_rls.sql.

-- ------------------------------------------------------------- organizations
create table organizations (
    id          uuid primary key default gen_random_uuid(),
    name        text not null unique,
    domain      text,
    industry    text,
    size_band   text,
    city        text,
    country     text,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
);

-- ------------------------------------------------------------------ contacts
create table contacts (
    id              uuid primary key default gen_random_uuid(),
    organization_id uuid references organizations(id),
    full_name       text not null,
    email           text,
    phone           text,
    title           text,
    seniority       text check (seniority in ('senior', 'junior')),
    source          text,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);
create index contacts_org_idx on contacts (organization_id);
create index contacts_email_idx on contacts (lower(email));

-- --------------------------------------------------------------------- deals
create table deals (
    id                 uuid primary key default gen_random_uuid(),
    organization_id    uuid not null references organizations(id),
    primary_contact_id uuid references contacts(id),
    title              text not null,
    stage              text not null default 'lead'
                       check (stage in ('lead', 'qualified', 'proposal', 'negotiation', 'won', 'lost')),
    value              numeric(14, 2) not null default 0 check (value >= 0),
    currency           text not null default 'USD',
    owner              text,
    expected_close     date,
    created_at         timestamptz not null default now(),
    updated_at         timestamptz not null default now()
);
create index deals_org_idx on deals (organization_id);
create index deals_stage_idx on deals (stage);

-- ------------------------------------------------------------- workflow_runs
-- One row per workflow run; also the job queue (see workflows/runner.py).
create table workflow_runs (
    id            uuid primary key default gen_random_uuid(),
    workflow      text not null,
    trigger_event text not null,
    trigger_key   text,
    payload       jsonb not null default '{}'::jsonb,
    status        text not null default 'queued'
                  check (status in ('queued', 'running', 'awaiting_review', 'succeeded', 'failed', 'rejected')),
    steps         jsonb not null default '[]'::jsonb,
    output        jsonb,
    error         text,
    review        jsonb,
    attempts      integer not null default 0,
    locked_by     text,
    queued_at     timestamptz not null default now(),
    started_at    timestamptz,
    finished_at   timestamptz,
    updated_at    timestamptz not null default now(),
    -- the same trigger never queues the same workflow twice
    unique (workflow, trigger_key)
);
create index workflow_runs_queue_idx on workflow_runs (queued_at) where status = 'queued';
create index workflow_runs_status_idx on workflow_runs (status);

-- ---------------------------------------------------------------- activities
-- The append-only log of everything that happens: notes, emails, calls,
-- meetings, stage changes and field changes. Filled by triggers for deals and
-- contacts (0002) and by people/workflows for the rest.
create table activities (
    id              uuid primary key default gen_random_uuid(),
    kind            text not null check (kind in
                    ('note', 'email', 'call', 'meeting', 'stage_change', 'record_change', 'workflow')),
    entity_type     text not null check (entity_type in ('deal', 'contact', 'organization', 'document', 'proposal')),
    entity_id       uuid,
    deal_id         uuid references deals(id) on delete set null,
    contact_id      uuid references contacts(id) on delete set null,
    organization_id uuid references organizations(id) on delete set null,
    actor           text,
    summary         text not null,
    detail          jsonb not null default '{}'::jsonb,
    occurred_at     timestamptz not null default clock_timestamp(),
    created_at      timestamptz not null default now()
);
create index activities_deal_idx on activities (deal_id, occurred_at);
create index activities_contact_idx on activities (contact_id, occurred_at);
create index activities_entity_idx on activities (entity_type, entity_id);
create index activities_kind_idx on activities (kind);

-- ----------------------------------------------------------------- documents
create table documents (
    id              uuid primary key default gen_random_uuid(),
    deal_id         uuid references deals(id) on delete set null,
    organization_id uuid references organizations(id),
    kind            text not null check (kind in ('rfp_brief', 'email', 'meeting_note', 'other')),
    format          text not null check (format in ('pdf', 'docx', 'txt')),
    title           text,
    filename        text,
    content         text not null,
    content_sha256  text,
    created_at      timestamptz not null default now()
);
create index documents_deal_idx on documents (deal_id);

-- ----------------------------------------------------------------- proposals
create table proposals (
    id          uuid primary key default gen_random_uuid(),
    deal_id     uuid not null references deals(id),
    title       text not null,
    status      text not null default 'draft'
                check (status in ('draft', 'in_review', 'approved', 'sent', 'rejected')),
    body        text,
    total_value numeric(14, 2) check (total_value is null or total_value >= 0),
    created_by  text,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
);
create index proposals_deal_idx on proposals (deal_id);

-- ----------------------------------------------------------------- sequences
-- A follow-up sequence (day 0 / 3 / 7 style); steps is an ordered JSON array.
create table sequences (
    id          uuid primary key default gen_random_uuid(),
    name        text not null,
    deal_id     uuid references deals(id),
    contact_id  uuid references contacts(id),
    status      text not null default 'active' check (status in ('active', 'paused', 'stopped', 'completed')),
    steps       jsonb not null default '[]'::jsonb,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
);

-- --------------------------------------------------------------------- tasks
create table tasks (
    id            uuid primary key default gen_random_uuid(),
    deal_id       uuid references deals(id),
    contact_id    uuid references contacts(id),
    title         text not null,
    status        text not null default 'open' check (status in ('open', 'done', 'cancelled')),
    due_date      date,
    assignee      text,
    source_run_id uuid references workflow_runs(id) on delete set null,
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now(),
    completed_at  timestamptz
);
create index tasks_deal_idx on tasks (deal_id);
create index tasks_open_idx on tasks (due_date) where status = 'open';
