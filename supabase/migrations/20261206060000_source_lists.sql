-- Site lists for the watch form (cities, a city's movies, a city's theatres), stored so the
-- form reads them from the database instead of the ticketing site. Refreshed every 12 hours
-- by the backend. One row per (site, kind, city). Safe to run more than once.

begin;

create table if not exists public.source_lists (
    source      text      not null,
    kind        text      not null,  -- 'cities', 'movies' or 'venues'
    key         text      not null,  -- city code ('' for the city list)
    items       jsonb     not null default '[]'::jsonb,
    fetched_at  timestamp not null default (now() at time zone 'Asia/Kolkata'),
    primary key (source, kind, key),
    constraint source_lists_kind_known check (kind in ('cities', 'movies', 'venues')),
    constraint source_lists_items_array check (jsonb_typeof(items) = 'array')
);
comment on table public.source_lists is 'Cached city, movie and theatre lists per ticketing site. Shared by all users.';

alter table public.source_lists enable row level security;

do $$
declare r text;
begin
    foreach r in array array['anon', 'authenticated'] loop
        continue when not exists (select 1 from pg_roles where rolname = r);
        execute format('revoke all on table public.source_lists from %I', r);
    end loop;
end
$$;

commit;
