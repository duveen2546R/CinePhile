from datetime import date, datetime

from app.diff import (BOOKING_OPENED, DATES_OPEN, NEW_SHOW, NOT_OPEN_YET, SHOWS_FOUND, PreviousSnapshot,
                      apply_filters, detect, format_matches)
from app.sources.base import BOOKABLE, COMING_SOON, Show, ShowSnapshot, WatchSpec


def mk(venue="V1", hh=10, fmt="2D", lang="English", day=17) -> Show:
    return Show(venue_id=venue, venue_name=f"Venue {venue}", movie_id="M1", movie_name="Movie",
                show_datetime=datetime(2026, 12, day, hh, 0), format=fmt, language=lang)


SPEC = WatchSpec(city_code="MUMBAI", movie_query="Movie", movie_id="M1")


def test_format_matching():
    assert format_matches("IMAX 2D", ["IMAX"])
    assert format_matches("MS - Inf Vsn 4DX 3D", ["4DX"])
    assert format_matches("DOLBY CINEMA 2D", ["dolby"])
    assert format_matches("DOLBY CINEMA 2D", ["Dolby Cinema"])
    assert not format_matches("2D", ["IMAX"])
    assert not format_matches("MX4D 3D", ["4DX"])  # token match, not substring
    assert format_matches("anything", [])


def test_filters():
    shows = [mk("V1", fmt="IMAX 2D"), mk("V2", fmt="2D"), mk("V1", fmt="2D", lang="Hindi", day=20)]
    spec = WatchSpec(city_code="X", movie_query="m", venue_ids=["V1"])
    assert len(apply_filters(shows, spec)) == 2
    spec = WatchSpec(city_code="X", movie_query="m", formats=["IMAX"])
    assert [s.venue_id for s in apply_filters(shows, spec)] == ["V1"]
    spec = WatchSpec(city_code="X", movie_query="m", language="hindi")
    assert len(apply_filters(shows, spec)) == 1
    spec = WatchSpec(city_code="X", movie_query="m", date_from=date(2026, 12, 18))
    assert len(apply_filters(shows, spec)) == 1


def snap(*shows, open_dates=None, status=BOOKABLE):
    shows = list(shows)
    dates = sorted(set(open_dates or []) | {s.show_datetime.date() for s in shows})
    return ShowSnapshot(status, "M1", "Movie", "u", shows, dates)


def prev_of(s: ShowSnapshot) -> PreviousSnapshot:
    return PreviousSnapshot(s.movie_status, {x.key("bms") for x in s.shows}, list(s.shows), set(s.open_dates))


def test_first_poll_reports_only_that_it_is_already_open():
    shows, events, status = detect("bms", SPEC, None, snap(mk(hh=10), mk(hh=21)))
    assert status == SHOWS_FOUND
    assert [(e.kind, e.open_date) for e in events] == [(BOOKING_OPENED, None)]  # not one per show


def test_new_show_detected_once():
    s1 = mk(hh=10)
    s2 = mk(hh=21, fmt="IMAX 2D")
    _, events, _ = detect("bms", SPEC, prev_of(snap(s1)), snap(s1, s2, s2))
    assert [(e.kind, e.show.format) for e in events] == [(NEW_SHOW, "IMAX 2D")]


def test_booking_opened_for_the_movie():
    _, events, _ = detect("bms", SPEC, prev_of(snap(status=COMING_SOON)), snap(mk()))
    assert [e.kind for e in events] == [BOOKING_OPENED, NEW_SHOW]
    assert events[0].open_date is None and events[0].booking_url == "u"


def test_filtered_out_shows_do_not_alert():
    spec = WatchSpec(city_code="X", movie_query="m", formats=["4DX"])
    _, events, status = detect("bms", spec, prev_of(snap()), snap(mk(fmt="2D")))
    assert events == [] and status == DATES_OPEN  # on sale, just no 4DX show


# ---- the reported bug: on sale in the city, but not for the watch's own date / theatre

THEATRE_21 = WatchSpec(city_code="chennai", movie_query="Dune", movie_id="M1", venue_ids=["V9"],
                       date_from=date(2026, 12, 21), date_to=date(2026, 12, 22), watch_id=7)


def test_status_is_not_open_when_only_other_dates_are_on_sale():
    city = snap(mk("V1", day=17), mk("V9", day=17), open_dates=[date(2026, 12, 18)])
    _, events, status = detect("bms", THEATRE_21, prev_of(snap(status=COMING_SOON)), city)
    assert status == NOT_OPEN_YET and events == []


def test_date_open_in_city_but_not_at_your_theatre():
    city = snap(mk("V1", day=17), open_dates=[date(2026, 12, 21)])
    _, events, status = detect("bms", THEATRE_21, prev_of(snap(mk("V1", day=17))), city)
    assert status == DATES_OPEN and events == []  # a theatre filter needs a real show


def test_booking_opens_when_your_theatre_gets_a_show_on_your_date():
    before = snap(mk("V1", day=17), open_dates=[date(2026, 12, 21)])
    after = snap(mk("V1", day=17), mk("V9", day=21, hh=19))
    _, events, status = detect("bms", THEATRE_21, prev_of(before), after)
    assert status == SHOWS_FOUND
    assert [(e.kind, e.open_date) for e in events] == [(BOOKING_OPENED, date(2026, 12, 21)),
                                                       (NEW_SHOW, None)]
    assert events[0].dedupe_key.endswith("|2026-12-21|w7")
    # next check: nothing new
    _, again, _ = detect("bms", THEATRE_21, prev_of(after), after)
    assert again == []


def test_unfiltered_watch_opens_per_date_from_the_site_date_list():
    spec = WatchSpec(city_code="c", movie_query="m", date_from=date(2026, 12, 21), date_to=date(2026, 12, 22))
    before = snap(mk(day=17), open_dates=[date(2026, 12, 20)])
    after = snap(mk(day=17), open_dates=[date(2026, 12, 20), date(2026, 12, 21)])
    _, events, status = detect("bms", spec, prev_of(before), after)
    assert status == DATES_OPEN
    assert [(e.kind, e.open_date) for e in events] == [(BOOKING_OPENED, date(2026, 12, 21))]


def test_old_snapshots_without_dates_never_raise_booking_opened():
    old = PreviousSnapshot(BOOKABLE, set(), [], None)
    _, events, _ = detect("bms", THEATRE_21, old, snap(mk("V9", day=21)))
    assert [e.kind for e in events] == [NEW_SHOW]


# ---- theatre watch: date opens at the theatre, but the site only shows first-date times

from app.diff import OPEN_AT_THEATRE  # noqa: E402

RUKMINI = WatchSpec(city_code="tirupati", movie_query="Alias Rukmini", movie_id="M1", venue_ids=["SV"],
                    language="Telugu", date_from=date(2026, 12, 6), date_to=date(2026, 12, 6), watch_id=3)


def snap_v(shows, city_dates, venue_dates):
    s = snap(*shows, open_dates=city_dates)
    s.venue_open_dates = venue_dates
    s.venue_likely_dates = {}
    return s


def prev_v(s):
    p = prev_of(s)
    p.venue_open_dates = {k: set(v) for k, v in s.venue_open_dates.items()} if s.venue_open_dates is not None else None
    p.venue_likely_dates = {}
    return p


def test_date_opening_at_your_theatre_waits_for_selected_language():
    d5, d6 = date(2026, 12, 5), date(2026, 12, 6)
    first_day = [mk("SV", day=5, lang="Telugu")]
    before = snap_v(first_day, [d5], {"SV": [d5]})
    after = snap_v(first_day, [d5, d6], {"SV": [d5, d6]})
    _, events, status = detect("bms", RUKMINI, prev_v(before), after)
    assert status == OPEN_AT_THEATRE
    assert events == []
    _, again, _ = detect("bms", RUKMINI, prev_v(after), after)
    assert again == []


def test_date_open_elsewhere_in_city_but_not_at_your_theatre():
    d5, d6 = date(2026, 12, 5), date(2026, 12, 6)
    after = snap_v([mk("SV", day=5, lang="Telugu")], [d5, d6], {"SV": [d5]})
    _, events, status = detect("bms", RUKMINI, prev_v(snap_v([], [d5], {"SV": [d5]})), after)
    assert status == DATES_OPEN and events == []


def test_first_check_of_theatre_dates_is_a_baseline():
    d5, d6 = date(2026, 12, 5), date(2026, 12, 6)
    old = prev_of(snap(mk("SV", day=5, lang="Telugu"), open_dates=[d5]))  # venue dates unknown
    _, events, status = detect("bms", RUKMINI, old, snap_v([], [d5, d6], {"SV": [d5, d6]}))
    assert status == OPEN_AT_THEATRE and events == []


# ---- theatre screening a language version the movie page doesn't show (Vimal / Avengers Telugu)

from app.diff import LIKELY_AT_THEATRE  # noqa: E402

VIMAL = WatchSpec(city_code="hyderabad", movie_query="Avengers", movie_id="M1", venue_ids=["VIMAL"],
                  date_from=date(2026, 12, 20), date_to=date(2026, 12, 21), watch_id=11)


def snap_l(city_dates, likely):
    s = snap(mk("OTHER", day=17), open_dates=city_dates)
    s.venue_open_dates, s.venue_likely_dates = {}, likely
    return s


def prev_l(s):
    p = prev_of(s)
    p.venue_open_dates = {}
    p.venue_likely_dates = {k: set(v) for k, v in s.venue_likely_dates.items()}
    return p


def test_unidentified_theatre_activity_does_not_alert():
    d17, d20 = date(2026, 12, 17), date(2026, 12, 20)
    before = snap_l([d17], {"VIMAL": [d17]})
    after = snap_l([d17, d20], {"VIMAL": [d17, d20]})
    _, events, status = detect("bms", VIMAL, prev_l(before), after)
    assert status == LIKELY_AT_THEATRE
    assert events == []
    _, first, _ = detect("bms", VIMAL, None, after)
    assert first == []
    _, again, _ = detect("bms", VIMAL, prev_l(after), after)
    assert again == []


def test_confirmation_after_unidentified_activity_emits_booking_alert():
    d20 = date(2026, 12, 20)
    before = snap_l([d20], {"VIMAL": [d20]})
    after = snap_l([d20], {"VIMAL": [d20]})
    after.venue_open_dates = {"VIMAL": [d20]}
    _, events, status = detect("district", VIMAL, prev_l(before), after)
    assert status == OPEN_AT_THEATRE
    assert [(e.kind, e.open_date, e.confidence) for e in events] == [(BOOKING_OPENED, d20, "confirmed")]


def test_theatre_dates_cannot_confirm_language_or_format_filters():
    d20 = date(2026, 12, 20)
    s = snap_l([d20], {})
    s.venue_open_dates = {"VIMAL": [d20]}
    for filters in ({"language": "Telugu"}, {"formats": ["IMAX"]}):
        spec = WatchSpec(city_code="X", movie_query="Movie", movie_id="M1", venue_ids=["VIMAL"],
                         date_from=d20, date_to=d20, **filters)
        _, events, _ = detect("district", spec, None, s)
        assert events == []


def test_confirmed_beats_likely():
    d20 = date(2026, 12, 20)
    s = snap_l([d20], {"VIMAL": [d20]})
    s.venue_open_dates = {"VIMAL": [d20]}
    _, _, status = detect("bms", VIMAL, None, s)
    assert status == OPEN_AT_THEATRE


def test_likely_needs_the_movie_on_sale_in_the_city_that_day():
    d20 = date(2026, 12, 20)
    _, events, status = detect("bms", VIMAL, prev_l(snap_l([], {"VIMAL": []})), snap_l([], {"VIMAL": [d20]}))
    assert status != LIKELY_AT_THEATRE and events == []


def test_first_poll_of_a_watch_that_is_not_open_says_nothing():
    _, events, status = detect("bms", THEATRE_21, None, snap(mk("V1", day=17)))
    assert events == [] and status == NOT_OPEN_YET


def test_first_poll_already_open_for_your_date_at_your_theatre():
    d6 = date(2026, 12, 6)
    s = snap(mk("SV", day=5, lang="Telugu"), open_dates=[d6])
    s.venue_open_dates, s.venue_likely_dates = {"SV": [d6]}, {}
    spec = WatchSpec(city_code="tirupati", movie_query="x", movie_id="M1", venue_ids=["SV"],
                     date_from=d6, date_to=d6, watch_id=9)
    _, events, _ = detect("bms", spec, None, s)
    assert [(e.kind, e.open_date, e.confidence) for e in events] == [(BOOKING_OPENED, d6, "confirmed")]
