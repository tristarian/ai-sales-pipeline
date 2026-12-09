-- 0006: proposal generation and the review queue.
--
-- proposals (created in 0001) gains what a generated draft needs: the template it came from, one record per slot
-- (filled, missing or flagged, with the source fields it cites), the flags, a snapshot of the source fields the
-- draft was written from, the workflow run, and the review record.
--
-- The rules of the queue are enforced here, not only in Python:
--   * a proposal is created as a draft;
--   * draft -> approved | rejected, approved -> sent, nothing else;
--   * approving needs a reviewer, and a body that still carries a [[MISSING: ...]] or [[UNVERIFIED: ...]] flag
--     needs flags_acknowledged;
--   * only a draft can have its text changed, even in an update that also changes the status; changing a draft's
--     text clears flags_acknowledged, so approving in the same update re-checks the flags against the new text.

alter table proposals
    add column template           text,
    add column slots              jsonb not null default '{}'::jsonb,
    add column flags              jsonb not null default '[]'::jsonb,
    add column sources            jsonb not null default '{}'::jsonb,
    add column run_id             uuid references workflow_runs(id) on delete set null,
    add column flags_acknowledged boolean not null default false,
    add column reviewed_by        text,
    add column reviewed_at        timestamptz,
    add column review_note        text,
    add column sent_at            timestamptz;

create index proposals_status_idx on proposals (status, created_at);

create function proposals_guard() returns trigger language plpgsql as $$
begin
    if tg_op = 'INSERT' then
        if new.status <> 'draft' then
            raise exception 'a proposal is created as a draft, not as %', new.status using errcode = 'check_violation';
        end if;
        return new;
    end if;

    -- Content is frozen once a proposal leaves draft, whether or not the status changes in the same update.
    if old.status <> 'draft' and (new.body is distinct from old.body or new.title is distinct from old.title
            or new.slots is distinct from old.slots or new.total_value is distinct from old.total_value
            or new.flags is distinct from old.flags or new.sources is distinct from old.sources
            or new.template is distinct from old.template) then
        raise exception 'only a draft can be edited (this one is %)', old.status using errcode = 'check_violation';
    end if;
    -- Any change to a draft's text voids an earlier acknowledgement of flags, including in the update that approves it.
    if old.status = 'draft' and new.body is distinct from old.body then
        new.flags_acknowledged := false;
    end if;

    if new.status <> old.status then
        if not ((old.status = 'draft' and new.status in ('approved', 'rejected'))
                or (old.status = 'approved' and new.status = 'sent')) then
            raise exception 'a proposal cannot go from % to %', old.status, new.status using errcode = 'check_violation';
        end if;
        if new.status in ('approved', 'rejected') and nullif(btrim(coalesce(new.reviewed_by, '')), '') is null then
            raise exception 'a review needs a reviewer' using errcode = 'check_violation';
        end if;
        if new.status = 'approved' then
            if new.body is null or btrim(new.body) = '' then
                raise exception 'an empty proposal cannot be approved' using errcode = 'check_violation';
            end if;
            if new.body ~ '\[\[(MISSING|UNVERIFIED): ' and not new.flags_acknowledged then
                raise exception 'the proposal still has flagged text; resolve it or acknowledge the flags' using errcode = 'check_violation';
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

create trigger proposals_guard_trg before insert or update on proposals
    for each row execute function proposals_guard();
