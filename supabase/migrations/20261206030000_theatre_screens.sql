-- Every screen seen at a theatre, kept across checks so the watch form can offer screens
-- that have no shows today, and so new show releases can be matched to known screens.
-- One row per (site, theatre, screen). Safe to run more than once.

begin;

create table if not exists public.theatre_screens (
    source      text      not null,
    venue_id    text      not null,
    screen      text      not null,  -- upper-cased, single-spaced, e.g. 'AUDI 5'
    venue_name  text,
    formats     jsonb     not null default '[]'::jsonb,  -- every format seen on it, e.g. ["IMAX 2D","IMAX 3D"]
    first_seen  timestamp not null default (now() at time zone 'Asia/Kolkata'),
    last_seen   timestamp not null default (now() at time zone 'Asia/Kolkata'),
    primary key (source, venue_id, screen),
    constraint theatre_screens_formats_array check (jsonb_typeof(formats) = 'array')
);
comment on table public.theatre_screens is 'Screens seen at each theatre on a ticketing site. Shared by all users.';

alter table public.theatre_screens enable row level security;

do $$
declare r text;
begin
    foreach r in array array['anon', 'authenticated'] loop
        continue when not exists (select 1 from pg_roles where rolname = r);
        execute format('revoke all on table public.theatre_screens from %I', r);
    end loop;
end
$$;

commit;
