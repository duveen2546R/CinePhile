-- Watches can name specific screens at their theatres ("<theatre id>:<screen>", e.g.
-- "1022274:AUDI 5"). Empty = any screen. Safe to run more than once.

begin;

alter table public.watches add column if not exists screens jsonb not null default '[]'::jsonb;
alter table public.watches drop constraint if exists watches_screens_array;
alter table public.watches add constraint watches_screens_array check (jsonb_typeof(screens) = 'array');

commit;
