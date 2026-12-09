-- Phone alarms through ntfy (https://ntfy.sh): each account's private ntfy topic. When tickets
-- open or held-back seats are released, Cinephile sends an urgent push to that topic as well as
-- the email, so the phone rings even at midnight. One row per account. Safe to run more than once.

begin;

create table if not exists public.phone_alarms (
    user_id     bigint    primary key references public.users (id) on delete cascade,
    topic       text      not null unique,   -- long and random: whoever knows it can read the alerts
    enabled     boolean   not null default true,
    created_at  timestamp not null default (now() at time zone 'Asia/Kolkata')
);
comment on table public.phone_alarms is 'Each account''s ntfy topic for urgent phone alarms.';

alter table public.phone_alarms enable row level security;

do $$
declare r text;
begin
    foreach r in array array['anon', 'authenticated'] loop
        continue when not exists (select 1 from pg_roles where rolname = r);
        execute format('revoke all on table public.phone_alarms from %I', r);
    end loop;
end
$$;

commit;
