-- "Just opened at your theatres" (premium): which movies each checked theatre had on each
-- date, and the movies that newly appeared there. Shared by everyone; no extra site requests.
-- Also: when each followed show's held-back rows were released (premium Openings feed).
-- Safe to run more than once.

begin;

create table if not exists public.theatre_day_movies (
    source      text      not null,
    venue_id    text      not null,
    day         date      not null,
    movie_ids   jsonb     not null default '[]'::jsonb,   -- every movie seen there that day so far
    checked_at  timestamp not null default (now() at time zone 'Asia/Kolkata'),
    primary key (source, venue_id, day),
    constraint theatre_day_movies_array check (jsonb_typeof(movie_ids) = 'array')
);

create table if not exists public.theatre_openings (
    source      text      not null,
    venue_id    text      not null,
    day         date      not null,
    movie_id    text      not null,
    movie_name  text      not null,
    venue_name  text,
    shows       jsonb     not null default '[]'::jsonb,   -- [{time, screen, label, format, language, availability}]
    booking_url text,
    found_at    timestamp not null default (now() at time zone 'Asia/Kolkata'),
    primary key (source, venue_id, day, movie_id),
    constraint theatre_openings_shows_array check (jsonb_typeof(shows) = 'array')
);
create index if not exists theatre_openings_found_idx on public.theatre_openings (found_at);

-- Seats released (premium): each released row of a followed show, with when it opened,
-- for the Openings feed. [{area, area_label, row, free, total, released_at}]
alter table public.seat_watches add column if not exists released_rows jsonb not null default '[]'::jsonb;
alter table public.seat_watches drop constraint if exists seat_watches_released_array;
alter table public.seat_watches add constraint seat_watches_released_array check (jsonb_typeof(released_rows) = 'array');

alter table public.theatre_day_movies enable row level security;
alter table public.theatre_openings   enable row level security;

do $$
declare r text;
begin
    foreach r in array array['anon', 'authenticated'] loop
        continue when not exists (select 1 from pg_roles where rolname = r);
        execute format('revoke all on table public.theatre_day_movies from %I', r);
        execute format('revoke all on table public.theatre_openings from %I', r);
    end loop;
end
$$;

commit;
