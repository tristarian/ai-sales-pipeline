-- 0003: row-level security from day one.
--
-- Roles:
--   admin          everything, every table.
--   member         read everything; insert and update the business tables; the
--                  activity log is insert-only; no deletes.
--   agent_readonly SELECT only. No insert/update/delete policy exists for this
--                  role, so writes are refused at the database even if a
--                  grant were added by mistake.
--
-- Policies are written out per table (no generation loop) so the contract is
-- reviewable at a glance. Every later migration that adds a table must add its
-- grants and policies here-style; a test asserts RLS is enabled and forced on
-- every application table.

do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'admin') then create role admin nologin; end if;
    if not exists (select 1 from pg_roles where rolname = 'member') then create role member nologin; end if;
    if not exists (select 1 from pg_roles where rolname = 'agent_readonly') then create role agent_readonly nologin; end if;
end
$$;

grant usage on schema public to admin, member, agent_readonly;

alter table organizations enable row level security; alter table organizations force row level security;
alter table contacts      enable row level security; alter table contacts      force row level security;
alter table deals         enable row level security; alter table deals         force row level security;
alter table activities    enable row level security; alter table activities    force row level security;
alter table documents     enable row level security; alter table documents     force row level security;
alter table proposals     enable row level security; alter table proposals     force row level security;
alter table sequences     enable row level security; alter table sequences     force row level security;
alter table tasks         enable row level security; alter table tasks         force row level security;
alter table workflow_runs enable row level security; alter table workflow_runs force row level security;

-- admin
create policy admin_all on organizations for all to admin using (true) with check (true);
create policy admin_all on contacts      for all to admin using (true) with check (true);
create policy admin_all on deals         for all to admin using (true) with check (true);
create policy admin_all on activities    for all to admin using (true) with check (true);
create policy admin_all on documents     for all to admin using (true) with check (true);
create policy admin_all on proposals     for all to admin using (true) with check (true);
create policy admin_all on sequences     for all to admin using (true) with check (true);
create policy admin_all on tasks         for all to admin using (true) with check (true);
create policy admin_all on workflow_runs for all to admin using (true) with check (true);

-- member: select + insert + update (no delete policy anywhere; activities has no update policy)
create policy member_select on organizations for select to member using (true);
create policy member_insert on organizations for insert to member with check (true);
create policy member_update on organizations for update to member using (true) with check (true);
create policy member_select on contacts      for select to member using (true);
create policy member_insert on contacts      for insert to member with check (true);
create policy member_update on contacts      for update to member using (true) with check (true);
create policy member_select on deals         for select to member using (true);
create policy member_insert on deals         for insert to member with check (true);
create policy member_update on deals         for update to member using (true) with check (true);
create policy member_select on activities    for select to member using (true);
create policy member_insert on activities    for insert to member with check (true);
create policy member_select on documents     for select to member using (true);
create policy member_insert on documents     for insert to member with check (true);
create policy member_update on documents     for update to member using (true) with check (true);
create policy member_select on proposals     for select to member using (true);
create policy member_insert on proposals     for insert to member with check (true);
create policy member_update on proposals     for update to member using (true) with check (true);
create policy member_select on sequences     for select to member using (true);
create policy member_insert on sequences     for insert to member with check (true);
create policy member_update on sequences     for update to member using (true) with check (true);
create policy member_select on tasks         for select to member using (true);
create policy member_insert on tasks         for insert to member with check (true);
create policy member_update on tasks         for update to member using (true) with check (true);
create policy member_select on workflow_runs for select to member using (true);
create policy member_insert on workflow_runs for insert to member with check (true);
create policy member_update on workflow_runs for update to member using (true) with check (true);

-- agent_readonly: SELECT only
create policy agent_readonly_select on organizations for select to agent_readonly using (true);
create policy agent_readonly_select on contacts      for select to agent_readonly using (true);
create policy agent_readonly_select on deals         for select to agent_readonly using (true);
create policy agent_readonly_select on activities    for select to agent_readonly using (true);
create policy agent_readonly_select on documents     for select to agent_readonly using (true);
create policy agent_readonly_select on proposals     for select to agent_readonly using (true);
create policy agent_readonly_select on sequences     for select to agent_readonly using (true);
create policy agent_readonly_select on tasks         for select to agent_readonly using (true);
create policy agent_readonly_select on workflow_runs for select to agent_readonly using (true);

-- grants (policies are the backstop where a grant is broader than needed)
grant all on all tables in schema public to admin;
grant select, insert, update on all tables in schema public to member;
revoke update on activities from member;
grant select on all tables in schema public to agent_readonly;
-- schema_migrations is bookkeeping, not application data
revoke all on schema_migrations from member, agent_readonly;
