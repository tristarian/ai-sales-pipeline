-- 0002: updated_at and the activity log.
--
-- Every insert, update and delete on deals and contacts writes an activity.
-- The function runs as the invoking role, so the log honours RLS: a role that
-- may write a deal also has the insert-only right on activities.

create or replace function set_updated_at() returns trigger
language plpgsql as $$
begin
    new.updated_at := now();
    return new;
end
$$;

do $$
declare t text;
begin
    foreach t in array array['organizations', 'contacts', 'deals', 'proposals', 'sequences', 'tasks', 'workflow_runs'] loop
        execute format(
            'create trigger trg_%1$s_updated before update on %1$I for each row execute function set_updated_at()', t);
    end loop;
end
$$;

-- log_activity(entity_type): attach with `execute function log_activity('deal')`.
create or replace function log_activity() returns trigger
language plpgsql as $$
declare
    etype   text := tg_argv[0];
    o       jsonb;
    n       jsonb;
    cur     jsonb;
    changed text[];
    k       text;
    v_kind  text := 'record_change';
    v_sum   text;
    v_det   jsonb;
    v_actor text := coalesce(nullif(current_setting('app.actor', true), ''), current_user::text);
    v_deal  uuid;
    v_contact uuid;
begin
    if tg_op = 'DELETE' then
        o := to_jsonb(old); cur := o;
        v_sum := initcap(etype) || ' deleted';
        v_det := jsonb_build_object('op', 'delete', 'before', o);
    elsif tg_op = 'INSERT' then
        n := to_jsonb(new); cur := n;
        v_sum := initcap(etype) || ' created';
        v_det := jsonb_build_object('op', 'insert');
        if etype = 'deal' then v_deal := new.id; else v_contact := new.id; end if;
    else
        o := to_jsonb(old); n := to_jsonb(new); cur := n;
        changed := array[]::text[];
        for k in select jsonb_object_keys(n) loop
            if k <> 'updated_at' and (o -> k) is distinct from (n -> k) then
                changed := changed || k;
            end if;
        end loop;
        if coalesce(array_length(changed, 1), 0) = 0 then
            return new;  -- nothing changed: nothing to log
        end if;
        v_det := jsonb_build_object('op', 'update', 'changed', to_jsonb(changed));
        v_sum := initcap(etype) || ' updated: ' || array_to_string(changed, ', ');
        if etype = 'deal' then
            v_deal := new.id;
            if (o ->> 'stage') is distinct from (n ->> 'stage') then
                v_kind := 'stage_change';
                v_sum := 'Stage changed from ' || (o ->> 'stage') || ' to ' || (n ->> 'stage');
                v_det := v_det || jsonb_build_object('from', o ->> 'stage', 'to', n ->> 'stage');
            end if;
        else
            v_contact := new.id;
        end if;
    end if;

    insert into activities (kind, entity_type, entity_id, deal_id, contact_id, organization_id, actor, summary, detail)
    values (v_kind, etype, (cur ->> 'id')::uuid, v_deal, v_contact,
            (cur ->> 'organization_id')::uuid, v_actor, v_sum, v_det);
    if tg_op = 'DELETE' then return old; end if;
    return new;
end
$$;

create trigger trg_deals_activity after insert or update or delete on deals
    for each row execute function log_activity('deal');
create trigger trg_contacts_activity after insert or update or delete on contacts
    for each row execute function log_activity('contact');
