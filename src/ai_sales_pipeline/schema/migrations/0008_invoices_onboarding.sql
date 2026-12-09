-- 0008: invoices, client onboarding and the gated outbox (milestone P5).
--
-- Rules held here, not only in Python:
--   * proposal line items change only while their proposal is a draft;
--   * an invoice is created as a draft; draft -> approved | rejected, approved -> sent, nothing else; approving needs a
--     reviewer, and flagged text needs flags_acknowledged; the content is frozen once it leaves draft;
--   * a deal has at most one live (draft, approved or sent) invoice, and at most one onboarding;
--   * invoice numbers come from a counter that rolls back with the draft that took it, so there are no gaps;
--   * a message is created pending; pending -> approved needs an approver; approved -> sent needs the approver on
--     record and a message id; sent and cancelled are final; the text is frozen once it leaves pending; and an
--     invoice email can only be queued, approved or sent while its invoice is approved.

alter table activities drop constraint activities_entity_type_check;
alter table activities add constraint activities_entity_type_check check (entity_type in
    ('deal', 'contact', 'organization', 'document', 'proposal', 'sequence', 'task', 'meeting', 'invoice', 'onboarding', 'message'));

-- ------------------------------------------------------- proposal line items
create table proposal_line_items (
    id          uuid primary key default gen_random_uuid(),
    proposal_id uuid not null references proposals(id),
    position    integer not null check (position >= 1),
    description text not null check (btrim(description) <> ''),
    quantity    numeric(12, 2) not null check (quantity > 0),
    unit_price  numeric(14, 2) not null check (unit_price >= 0),
    amount      numeric(14, 2) generated always as (round(quantity * unit_price, 2)) stored,
    created_at  timestamptz not null default now(),
    unique (proposal_id, position)
);

create function proposal_line_items_guard() returns trigger language plpgsql as $$
declare st text;
begin
    if tg_op in ('UPDATE', 'DELETE') then
        select status into st from proposals where id = old.proposal_id;
        if st is distinct from 'draft' then
            raise exception 'line items change only while the proposal is a draft (it is %)', coalesce(st, 'missing') using errcode = 'check_violation';
        end if;
    end if;
    if tg_op in ('INSERT', 'UPDATE') then
        select status into st from proposals where id = new.proposal_id;
        if st is distinct from 'draft' then
            raise exception 'line items change only while the proposal is a draft (it is %)', coalesce(st, 'missing') using errcode = 'check_violation';
        end if;
    end if;
    return case when tg_op = 'DELETE' then old else new end;
end
$$;
create trigger proposal_line_items_guard_trg before insert or update or delete on proposal_line_items
    for each row execute function proposal_line_items_guard();

-- ------------------------------------------------------------------ invoices
create table invoice_counters (
    year integer primary key,
    last integer not null check (last >= 1)
);

-- Takes the next number of the year. It runs inside the caller's transaction, so a draft that rolls back gives it back.
create function next_invoice_number(p_year integer) returns text language plpgsql as $$
declare n integer;
begin
    insert into invoice_counters (year, last) values (p_year, 1)
        on conflict (year) do update set last = invoice_counters.last + 1
        returning last into n;
    return 'INV-' || p_year || '-' || lpad(n::text, 4, '0');
end
$$;

create table invoices (
    id                 uuid primary key default gen_random_uuid(),
    deal_id            uuid not null references deals(id),
    organization_id    uuid not null references organizations(id),
    proposal_id        uuid not null references proposals(id),
    number             text not null unique,
    status             text not null default 'draft' check (status in ('draft', 'approved', 'sent', 'rejected')),
    issue_date         date not null,
    due_date           date not null,
    currency           text not null,
    lines              jsonb not null,
    total              numeric(14, 2) not null check (total > 0),
    body               text not null,
    flags              jsonb not null default '[]'::jsonb,
    sources            jsonb not null default '{}'::jsonb,
    flags_acknowledged boolean not null default false,
    run_id             uuid references workflow_runs(id) on delete set null,
    created_by         text,
    reviewed_by        text,
    reviewed_at        timestamptz,
    review_note        text,
    sent_at            timestamptz,
    created_at         timestamptz not null default now(),
    updated_at         timestamptz not null default now(),
    check (due_date >= issue_date)
);
create unique index invoices_one_live_per_deal on invoices (deal_id) where status in ('draft', 'approved', 'sent');
create index invoices_status_idx on invoices (status, created_at);
create trigger trg_invoices_updated before update on invoices for each row execute function set_updated_at();

create function invoices_guard() returns trigger language plpgsql as $$
begin
    if tg_op = 'INSERT' then
        if new.status <> 'draft' then
            raise exception 'an invoice is created as a draft, not as %', new.status using errcode = 'check_violation';
        end if;
        return new;
    end if;

    if old.status <> 'draft' and (new.body is distinct from old.body or new.lines is distinct from old.lines
            or new.total is distinct from old.total or new.number is distinct from old.number
            or new.issue_date is distinct from old.issue_date or new.due_date is distinct from old.due_date
            or new.currency is distinct from old.currency or new.flags is distinct from old.flags
            or new.sources is distinct from old.sources or new.deal_id is distinct from old.deal_id
            or new.proposal_id is distinct from old.proposal_id) then
        raise exception 'only a draft can be edited (this one is %)', old.status using errcode = 'check_violation';
    end if;
    if old.status = 'draft' and new.body is distinct from old.body then
        new.flags_acknowledged := false;
    end if;

    if new.status <> old.status then
        if not ((old.status = 'draft' and new.status in ('approved', 'rejected'))
                or (old.status = 'approved' and new.status = 'sent')) then
            raise exception 'an invoice cannot go from % to %', old.status, new.status using errcode = 'check_violation';
        end if;
        if new.status in ('approved', 'rejected') and nullif(btrim(coalesce(new.reviewed_by, '')), '') is null then
            raise exception 'a review needs a reviewer' using errcode = 'check_violation';
        end if;
        if new.status = 'approved' then
            if new.body ~ '\[\[(MISSING|UNVERIFIED): ' and not new.flags_acknowledged then
                raise exception 'the invoice still has flagged text; resolve it or acknowledge the flags' using errcode = 'check_violation';
            end if;
            new.reviewed_at := coalesce(new.reviewed_at, now());
        end if;
        if new.status = 'rejected' then
            new.reviewed_at := coalesce(new.reviewed_at, now());
        end if;
        if new.status = 'sent' then
            new.sent_at := coalesce(new.sent_at, now());
        end if;
    end if;
    return new;
end
$$;
create trigger invoices_guard_trg before insert or update on invoices
    for each row execute function invoices_guard();

-- ------------------------------------------------------------ outbound messages
create table outbound_messages (
    id          uuid primary key default gen_random_uuid(),
    kind        text not null check (kind in ('invoice', 'welcome')),
    deal_id     uuid references deals(id),
    contact_id  uuid references contacts(id),
    invoice_id  uuid references invoices(id),
    to_email    text not null,
    subject     text not null check (btrim(subject) <> '' and subject !~ '[\r\n]'),
    body        text not null check (btrim(body) <> ''),
    status      text not null default 'pending' check (status in ('pending', 'approved', 'sent', 'cancelled')),
    approved_by text,
    approved_at timestamptz,
    message_id  text,
    sent_at     timestamptz,
    attempts    integer not null default 0,
    last_error  text,
    run_id      uuid references workflow_runs(id) on delete set null,
    created_by  text,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    check ((kind = 'invoice') = (invoice_id is not null))
);
create unique index outbound_one_per_invoice on outbound_messages (invoice_id) where status <> 'cancelled';
create unique index outbound_one_welcome_per_deal on outbound_messages (deal_id) where kind = 'welcome' and status <> 'cancelled';
create index outbound_due_idx on outbound_messages (created_at) where status = 'approved';
create trigger trg_outbound_messages_updated before update on outbound_messages for each row execute function set_updated_at();

create function outbound_messages_guard() returns trigger language plpgsql as $$
declare inv_status text;
begin
    if new.invoice_id is not null and (tg_op = 'INSERT' or new.status is distinct from old.status) and new.status <> 'cancelled' then
        select status into inv_status from invoices where id = new.invoice_id;
        if inv_status is distinct from 'approved' and not (inv_status = 'sent' and new.status = 'sent') then
            raise exception 'an invoice email needs an approved invoice (it is %)', coalesce(inv_status, 'missing') using errcode = 'check_violation';
        end if;
    end if;
    if tg_op = 'INSERT' then
        if new.status <> 'pending' then
            raise exception 'a message is created pending, not as %', new.status using errcode = 'check_violation';
        end if;
        return new;
    end if;
    if old.status in ('sent', 'cancelled') and (to_jsonb(new) - 'updated_at') is distinct from (to_jsonb(old) - 'updated_at') then
        raise exception 'a % message cannot change', old.status using errcode = 'check_violation';
    end if;
    if old.status <> 'pending' and (new.subject is distinct from old.subject or new.body is distinct from old.body
            or new.to_email is distinct from old.to_email or new.invoice_id is distinct from old.invoice_id
            or new.kind is distinct from old.kind) then
        raise exception 'only a pending message can be edited (this one is %)', old.status using errcode = 'check_violation';
    end if;
    if new.status <> old.status then
        if not ((old.status = 'pending' and new.status in ('approved', 'cancelled'))
                or (old.status = 'approved' and new.status in ('sent', 'cancelled'))) then
            raise exception 'a message cannot go from % to %', old.status, new.status using errcode = 'check_violation';
        end if;
        if new.status = 'approved' then
            if nullif(btrim(coalesce(new.approved_by, '')), '') is null then
                raise exception 'approving a message needs an approver' using errcode = 'check_violation';
            end if;
            new.approved_at := coalesce(new.approved_at, now());
        end if;
        if new.status = 'sent' then
            if nullif(btrim(coalesce(new.approved_by, '')), '') is null or new.approved_at is null then
                raise exception 'a message that was not approved cannot be sent' using errcode = 'check_violation';
            end if;
            if new.message_id is null then
                raise exception 'a sent message needs its message id' using errcode = 'check_violation';
            end if;
            new.sent_at := coalesce(new.sent_at, now());
        end if;
    end if;
    return new;
end
$$;
create trigger outbound_messages_guard_trg before insert or update on outbound_messages
    for each row execute function outbound_messages_guard();

-- --------------------------------------------------------------- onboardings
create table onboardings (
    id                 uuid primary key default gen_random_uuid(),
    deal_id            uuid not null unique references deals(id),
    template           text not null,
    task_ids           jsonb not null default '[]'::jsonb,
    welcome_message_id uuid references outbound_messages(id),
    run_id             uuid references workflow_runs(id) on delete set null,
    created_at         timestamptz not null default now()
);

-- ------------------------------------------------------------------- RLS
alter table proposal_line_items enable row level security; alter table proposal_line_items force row level security;
alter table invoice_counters    enable row level security; alter table invoice_counters    force row level security;
alter table invoices            enable row level security; alter table invoices            force row level security;
alter table outbound_messages   enable row level security; alter table outbound_messages   force row level security;
alter table onboardings         enable row level security; alter table onboardings         force row level security;

create policy admin_all on proposal_line_items for all to admin using (true) with check (true);
create policy admin_all on invoice_counters    for all to admin using (true) with check (true);
create policy admin_all on invoices            for all to admin using (true) with check (true);
create policy admin_all on outbound_messages   for all to admin using (true) with check (true);
create policy admin_all on onboardings         for all to admin using (true) with check (true);

create policy member_select on proposal_line_items for select to member using (true);
create policy member_insert on proposal_line_items for insert to member with check (true);
create policy member_update on proposal_line_items for update to member using (true) with check (true);
create policy member_select on invoice_counters    for select to member using (true);
create policy member_insert on invoice_counters    for insert to member with check (true);
create policy member_update on invoice_counters    for update to member using (true) with check (true);
create policy member_select on invoices            for select to member using (true);
create policy member_insert on invoices            for insert to member with check (true);
create policy member_update on invoices            for update to member using (true) with check (true);
create policy member_select on outbound_messages   for select to member using (true);
create policy member_insert on outbound_messages   for insert to member with check (true);
create policy member_update on outbound_messages   for update to member using (true) with check (true);
create policy member_select on onboardings         for select to member using (true);
create policy member_insert on onboardings         for insert to member with check (true);

create policy agent_readonly_select on proposal_line_items for select to agent_readonly using (true);
create policy agent_readonly_select on invoice_counters    for select to agent_readonly using (true);
create policy agent_readonly_select on invoices            for select to agent_readonly using (true);
create policy agent_readonly_select on outbound_messages   for select to agent_readonly using (true);
create policy agent_readonly_select on onboardings         for select to agent_readonly using (true);

grant all on proposal_line_items, invoice_counters, invoices, outbound_messages, onboardings to admin;
grant select, insert, update on proposal_line_items, invoice_counters, invoices, outbound_messages to member;
grant select, insert on onboardings to member;
grant select on proposal_line_items, invoice_counters, invoices, outbound_messages, onboardings to agent_readonly;
