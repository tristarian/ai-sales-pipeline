-- 0007: follow-ups. Sequences with approved steps, reminders, calendar events.
--
-- Rules held here, not only in Python:
--   * a step is created pending; pending -> approved needs an approver; approved -> sent needs the approver on
--     record, a message id, and a sequence that is still active; sent and cancelled are final; the text of a step
--     is frozen once it leaves pending;
--   * a sequence is active or paused or finished; stopped and completed are final; stopping cancels its open steps;
--   * a deal that changes stage stops its live sequences;
--   * every sequence change is written to the activity log.

alter table activities drop constraint activities_entity_type_check;
alter table activities add constraint activities_entity_type_check check (entity_type in
    ('deal', 'contact', 'organization', 'document', 'proposal', 'sequence', 'task', 'meeting'));

-- one reply per message id, however many times the mailbox is polled
create unique index activities_inbound_message_uq on activities ((detail ->> 'message_id'))
    where kind = 'email' and detail ->> 'direction' = 'inbound';

-- ---------------------------------------------------------------- sequences
alter table sequences
    add column stage_at_start text,
    add column started_by     text,
    add column started_at     timestamptz,
    add column finished_at    timestamptz,
    add column stop_reason    text,
    add column paused_reason  text;
create index sequences_status_idx on sequences (status);
-- a contact is in at most one live sequence, so nobody gets two follow-up streams
create unique index sequences_one_live_per_contact on sequences (contact_id) where status in ('active', 'paused');

create table sequence_steps (
    id          uuid primary key default gen_random_uuid(),
    sequence_id uuid not null references sequences(id) on delete cascade,
    position    integer not null check (position >= 1),
    day_offset  integer not null check (day_offset >= 0),
    to_email    text not null,
    subject     text not null,
    body        text not null,
    proposal_id uuid references proposals(id),
    status      text not null default 'pending' check (status in ('pending', 'approved', 'sent', 'cancelled')),
    approved_by text,
    approved_at timestamptz,
    due_at      timestamptz not null,
    attempts    integer not null default 0,
    last_error  text,
    message_id  text,
    sent_at     timestamptz,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    unique (sequence_id, position)
);
create index sequence_steps_due_idx on sequence_steps (due_at) where status in ('pending', 'approved');
create trigger trg_sequence_steps_updated before update on sequence_steps for each row execute function set_updated_at();

create function sequence_steps_guard() returns trigger language plpgsql as $$
declare seq_status text;
begin
    if tg_op = 'INSERT' then
        if new.status <> 'pending' then
            raise exception 'a step is created pending, not as %', new.status using errcode = 'check_violation';
        end if;
        return new;
    end if;
    if old.status in ('sent', 'cancelled') and (to_jsonb(new) - 'updated_at') is distinct from (to_jsonb(old) - 'updated_at') then
        raise exception 'a % step cannot change', old.status using errcode = 'check_violation';
    end if;
    if old.status <> 'pending' and (new.subject is distinct from old.subject or new.body is distinct from old.body
            or new.to_email is distinct from old.to_email or new.proposal_id is distinct from old.proposal_id) then
        raise exception 'only a pending step can be edited (this one is %)', old.status using errcode = 'check_violation';
    end if;
    if new.status <> old.status then
        if not ((old.status = 'pending' and new.status in ('approved', 'cancelled'))
                or (old.status = 'approved' and new.status in ('sent', 'cancelled'))) then
            raise exception 'a step cannot go from % to %', old.status, new.status using errcode = 'check_violation';
        end if;
        if new.status = 'approved' then
            if nullif(btrim(coalesce(new.approved_by, '')), '') is null then
                raise exception 'approving a step needs an approver' using errcode = 'check_violation';
            end if;
            new.approved_at := coalesce(new.approved_at, now());
        end if;
        if new.status = 'sent' then
            if nullif(btrim(coalesce(new.approved_by, '')), '') is null or new.approved_at is null then
                raise exception 'a step that was not approved cannot be sent' using errcode = 'check_violation';
            end if;
            if new.message_id is null then
                raise exception 'a sent step needs its message id' using errcode = 'check_violation';
            end if;
            select status into seq_status from sequences where id = new.sequence_id;
            if seq_status is distinct from 'active' then
                raise exception 'a step cannot be sent while its sequence is %', coalesce(seq_status, 'missing') using errcode = 'check_violation';
            end if;
            new.sent_at := coalesce(new.sent_at, now());
        end if;
    end if;
    return new;
end
$$;
create trigger sequence_steps_guard_trg before insert or update on sequence_steps
    for each row execute function sequence_steps_guard();

create function sequences_guard() returns trigger language plpgsql as $$
begin
    if tg_op = 'INSERT' then return new; end if;
    if old.status in ('stopped', 'completed') and new.status <> old.status then
        raise exception 'a % sequence stays %', old.status, old.status using errcode = 'check_violation';
    end if;
    if new.status in ('stopped', 'completed') and old.status <> new.status then
        new.finished_at := coalesce(new.finished_at, now());
    end if;
    return new;
end
$$;
create trigger sequences_guard_trg before insert or update on sequences
    for each row execute function sequences_guard();

-- the activity log for sequences, and the cancel of open steps when one stops
create function sequences_after() returns trigger language plpgsql as $$
declare
    v_actor text := coalesce(nullif(current_setting('app.actor', true), ''), current_user::text);
    v_org   uuid;
    v_sum   text;
    v_why   text;
begin
    select organization_id into v_org from contacts where id = new.contact_id;
    if tg_op = 'INSERT' then
        v_sum := 'Sequence started: ' || new.name;
        v_why := null;
    elsif new.status is distinct from old.status then
        v_why := coalesce(new.stop_reason, new.paused_reason);
        v_sum := 'Sequence ' || new.status || ': ' || new.name || coalesce(' (' || v_why || ')', '');
        if new.status = 'stopped' then
            update sequence_steps set status = 'cancelled' where sequence_id = new.id and status in ('pending', 'approved');
        end if;
    else
        return new;
    end if;
    insert into activities (kind, entity_type, entity_id, deal_id, contact_id, organization_id, actor, summary, detail)
    values ('workflow', 'sequence', new.id, new.deal_id, new.contact_id, v_org, v_actor, v_sum,
            jsonb_build_object('sequence_id', new.id::text, 'status', new.status, 'reason', v_why));
    return new;
end
$$;
create trigger sequences_after_trg after insert or update on sequences
    for each row execute function sequences_after();

-- a deal that changes stage ends the follow-up: the conversation has moved on
create function deals_stop_sequences() returns trigger language plpgsql as $$
begin
    if new.stage is distinct from old.stage then
        update sequences
           set status = 'stopped',
               stop_reason = 'deal stage changed from ' || old.stage || ' to ' || new.stage
         where deal_id = new.id and status in ('active', 'paused');
    end if;
    return new;
end
$$;
create trigger trg_deals_stop_sequences after update on deals
    for each row execute function deals_stop_sequences();

-- -------------------------------------------------------------------- tasks
alter table tasks
    add column remind_at   timestamptz,
    add column reminded_at timestamptz,
    add column sequence_id uuid references sequences(id) on delete set null,
    add column created_by  text;
create index tasks_reminder_idx on tasks (remind_at) where status = 'open' and reminded_at is null and remind_at is not null;

-- ---------------------------------------------------------- calendar events
create table calendar_events (
    id          uuid primary key default gen_random_uuid(),
    source      text not null,
    uid         text not null,
    starts_at   timestamptz not null,
    ends_at     timestamptz,
    summary     text,
    location    text,
    organizer   text,
    attendees   jsonb not null default '[]'::jsonb,
    contact_id  uuid references contacts(id) on delete set null,
    deal_id     uuid references deals(id) on delete set null,
    activity_id uuid references activities(id) on delete set null,
    created_at  timestamptz not null default now(),
    unique (source, uid, starts_at)
);

-- ------------------------------------------------------------------- RLS
alter table sequence_steps  enable row level security; alter table sequence_steps  force row level security;
alter table calendar_events enable row level security; alter table calendar_events force row level security;

create policy admin_all on sequence_steps  for all to admin using (true) with check (true);
create policy admin_all on calendar_events for all to admin using (true) with check (true);

create policy member_select on sequence_steps  for select to member using (true);
create policy member_insert on sequence_steps  for insert to member with check (true);
create policy member_update on sequence_steps  for update to member using (true) with check (true);
create policy member_select on calendar_events for select to member using (true);
create policy member_insert on calendar_events for insert to member with check (true);
create policy member_update on calendar_events for update to member using (true) with check (true);

create policy agent_readonly_select on sequence_steps  for select to agent_readonly using (true);
create policy agent_readonly_select on calendar_events for select to agent_readonly using (true);

grant all on sequence_steps, calendar_events to admin;
grant select, insert, update on sequence_steps, calendar_events to member;
grant select on sequence_steps, calendar_events to agent_readonly;
