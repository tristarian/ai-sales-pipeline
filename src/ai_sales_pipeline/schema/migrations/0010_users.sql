-- 0010: accounts for the screens (milestone P6).
--
-- One row per person who can sign in. The password is stored only as an argon2 hash. Only the admin role can read or
-- write this table: members and the read-only agent role get no policy, so they cannot see anyone's hash. The web
-- process looks an account up through the admin role, never as the signed-in member.

create table users (
    id            uuid primary key default gen_random_uuid(),
    email         text not null check (email = lower(btrim(email)) and email <> ''),
    full_name     text not null check (btrim(full_name) <> ''),
    role          text not null check (role in ('admin', 'member')),
    password_hash text not null check (password_hash like '$argon2%'),
    active        boolean not null default true,
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now()
);
create unique index users_email_uq on users (email);
create trigger trg_users_updated before update on users for each row execute function set_updated_at();

alter table users enable row level security; alter table users force row level security;
create policy admin_all on users for all to admin using (true) with check (true);

grant all on users to admin;
