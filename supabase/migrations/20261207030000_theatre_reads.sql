-- When each theatre's screens were last read in full (its first few open dates), and the
-- languages seen there. The watch form serves screens from theatre_screens and only reads
-- the ticketing site again once this is older than 12 hours. Safe to run more than once.

begin;

create table if not exists public.theatre_reads (
    source      text      not null,
    venue_id    text      not null,
    venue_name  text,
    languages   jsonb     not null default '[]'::jsonb,
    read_at     timestamp not null default (now() at time zone 'Asia/Kolkata'),
    primary key (source, venue_id),
    constraint theatre_reads_languages_array check (jsonb_typeof(languages) = 'array')
);
comment on table public.theatre_reads is 'Last full read of each theatre''s screens for the watch form. Shared by all users.';

alter table public.theatre_reads enable row level security;

do $$
declare r text;
begin
    foreach r in array array['anon', 'authenticated'] loop
        continue when not exists (select 1 from pg_roles where rolname = r);
        execute format('revoke all on table public.theatre_reads from %I', r);
    end loop;
end
$$;

commit;
