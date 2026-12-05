-- "Probably open at your theatre": the theatre opened your date, but the site's movie page
-- doesn't show which movie (e.g. the theatre screens a language version the page hides).
-- Safe to run more than once.

begin;

alter table public.snapshots add column if not exists venue_likely_dates jsonb;
alter table public.snapshots drop constraint if exists snapshots_venue_likely_dates_object;
alter table public.snapshots add constraint snapshots_venue_likely_dates_object
    check (venue_likely_dates is null or jsonb_typeof(venue_likely_dates) = 'object');

alter table public.show_events add column if not exists confidence text;
alter table public.show_events drop constraint if exists show_events_confidence_known;
alter table public.show_events add constraint show_events_confidence_known
    check (confidence is null or confidence in ('confirmed', 'likely'));

alter table public.watches drop constraint if exists watches_last_status_known;
alter table public.watches add constraint watches_last_status_known
    check (last_movie_status is null or last_movie_status in
           ('bookable', 'open_at_theatre', 'likely_at_theatre', 'dates_open', 'not_open_yet',
            'coming_soon', 'not_listed'));

commit;
