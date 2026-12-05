-- Dates on sale at each watched theatre, so a theatre watch knows when its date opens
-- even when the site only shows that theatre's times for the first date.
-- Safe to run more than once.

begin;

alter table public.snapshots add column if not exists venue_open_dates jsonb;
alter table public.snapshots drop constraint if exists snapshots_venue_open_dates_object;
alter table public.snapshots add constraint snapshots_venue_open_dates_object
    check (venue_open_dates is null or jsonb_typeof(venue_open_dates) = 'object');

--   open_at_theatre  one of the watch's dates is on sale at one of its theatres (times not shown yet)
alter table public.watches drop constraint if exists watches_last_status_known;
alter table public.watches add constraint watches_last_status_known
    check (last_movie_status is null or last_movie_status in
           ('bookable', 'open_at_theatre', 'dates_open', 'not_open_yet', 'coming_soon', 'not_listed'));

commit;
