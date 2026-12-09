-- 0004: document intelligence.
--
-- documents gains a status (a file we cannot read is recorded as unsupported, never dropped silently).
-- document_extractions is append-only: one row per extraction run; the newest row per document is current.
-- extracted_fields holds the verified fields of one extraction, each with the document lines it cites.
-- deal_facts is the deal-level merge across documents (newest wins, older differing values listed as conflicts).
-- tasks gains missing_field: an open question to the client about a schema field no document answers.

-- ---------------------------------------------------------------- documents
alter table documents drop constraint documents_format_check;
alter table documents add constraint documents_format_check
    check (format in ('pdf', 'docx', 'txt', 'image', 'other'));
alter table documents add column status text not null default 'ready'
    check (status in ('ready', 'unsupported', 'failed', 'empty'));
alter table documents add column status_detail text;
alter table documents add column uploaded_at timestamptz not null default now();

-- ------------------------------------------------------- document_extractions
create table document_extractions (
    id                uuid primary key default gen_random_uuid(),
    document_id       uuid not null references documents(id),
    deal_id           uuid references deals(id),
    run_id            uuid references workflow_runs(id) on delete set null,
    model             text,
    dropped           jsonb not null default '[]'::jsonb,
    suspicious_lines  jsonb not null default '[]'::jsonb,
    created_at        timestamptz not null default clock_timestamp()
);
create index document_extractions_doc_idx on document_extractions (document_id, created_at);

-- ----------------------------------------------------------- extracted_fields
create table extracted_fields (
    id            uuid primary key default gen_random_uuid(),
    extraction_id uuid not null references document_extractions(id),
    document_id   uuid not null references documents(id),
    deal_id       uuid references deals(id),
    field         text not null check (field in
                  ('scope', 'deliverables', 'budget', 'dates', 'decision_makers', 'constraints')),
    value         jsonb not null,
    citations     jsonb not null check (jsonb_typeof(citations) = 'array' and jsonb_array_length(citations) > 0),
    created_at    timestamptz not null default now(),
    unique (extraction_id, field)
);
create index extracted_fields_deal_idx on extracted_fields (deal_id, field);

-- ----------------------------------------------------------------- deal_facts
-- One row per (deal, field), always all six: found = false means no document answers it.
create table deal_facts (
    deal_id            uuid not null references deals(id),
    field              text not null check (field in
                       ('scope', 'deliverables', 'budget', 'dates', 'decision_makers', 'constraints')),
    found              boolean not null,
    value              jsonb,
    source_document_id uuid references documents(id),
    citations          jsonb not null default '[]'::jsonb,
    conflicts          jsonb not null default '[]'::jsonb,
    merged_at          timestamptz not null default now(),
    primary key (deal_id, field),
    check (found = (value is not null))
);

-- --------------------------------------------------------------------- tasks
alter table tasks add column missing_field text
    check (missing_field is null or missing_field in
           ('scope', 'deliverables', 'budget', 'dates', 'decision_makers', 'constraints'));
create unique index tasks_open_missing_field_uq on tasks (deal_id, missing_field)
    where status = 'open' and missing_field is not null;

-- ------------------------------------------------------------------- RLS
alter table document_extractions enable row level security; alter table document_extractions force row level security;
alter table extracted_fields     enable row level security; alter table extracted_fields     force row level security;
alter table deal_facts           enable row level security; alter table deal_facts           force row level security;

create policy admin_all on document_extractions for all to admin using (true) with check (true);
create policy admin_all on extracted_fields     for all to admin using (true) with check (true);
create policy admin_all on deal_facts           for all to admin using (true) with check (true);

-- member: select + insert (+ update for deal_facts, which is rewritten on every merge); never delete
create policy member_select on document_extractions for select to member using (true);
create policy member_insert on document_extractions for insert to member with check (true);
create policy member_select on extracted_fields     for select to member using (true);
create policy member_insert on extracted_fields     for insert to member with check (true);
create policy member_select on deal_facts           for select to member using (true);
create policy member_insert on deal_facts           for insert to member with check (true);
create policy member_update on deal_facts           for update to member using (true) with check (true);

create policy agent_readonly_select on document_extractions for select to agent_readonly using (true);
create policy agent_readonly_select on extracted_fields     for select to agent_readonly using (true);
create policy agent_readonly_select on deal_facts           for select to agent_readonly using (true);

grant all on document_extractions, extracted_fields, deal_facts to admin;
grant select, insert on document_extractions, extracted_fields to member;
grant select, insert, update on deal_facts to member;
grant select on document_extractions, extracted_fields, deal_facts to agent_readonly;
