-- A theatre screen's premium name as the site shows it (e.g. INOX "BIGPIX", PVR "INSIGNIA").
-- Null for an ordinary screen. Safe to run more than once.

begin;

alter table public.theatre_screens add column if not exists label text;

commit;
