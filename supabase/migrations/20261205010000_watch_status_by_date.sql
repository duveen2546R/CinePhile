-- Judge each watch by its own dates, theatres and formats, not the movie's city-wide status.
-- Safe to run more than once.

begin;

-- Dates the site lists as on sale in the city. Null = snapshot taken before this existed.
alter table public.snapshots add column if not exists open_dates jsonb;
alter table public.snapshots drop constraint if exists snapshots_open_dates_array;
alter table public.snapshots add constraint snapshots_open_dates_array
    check (open_dates is null or jsonb_typeof(open_dates) = 'array');

-- watches.last_movie_status is now the watch's own status:
--   bookable      at least one show matches all of the watch's filters
--   dates_open    one of the watch's dates is on sale in the city, but no matching show seen
--   not_open_yet  on sale in the city, but not for the watch's dates
alter table public.watches drop constraint if exists watches_last_status_known;
alter table public.watches add constraint watches_last_status_known
    check (last_movie_status is null or last_movie_status in
           ('bookable', 'dates_open', 'not_open_yet', 'coming_soon', 'not_listed'));
comment on column public.watches.last_movie_status is
    'This watch''s status: bookable (matching shows found), dates_open, not_open_yet, coming_soon, not_listed.';

-- The old status was the movie's city-wide one, which was misleading. Clear it; the next
-- check fills in the correct value. Old snapshots have no open_dates, so the next check
-- re-records dates without raising "bookings open" alerts.
update public.watches set last_movie_status = null
 where last_movie_status = 'bookable';

commit;
