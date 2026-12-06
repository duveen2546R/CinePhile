"""Request bodies for the API."""

from datetime import date
from typing import Optional

from pydantic import BaseModel, Field, model_validator

# District watches always name one movie, one date and at least one theatre, so the
# card can say exactly "Tickets Opened" or "Tickets Not Yet Released". Each theatre's
# page is read on every check, so the count is capped to keep checks fast.
DISTRICT_MAX_THEATRES = 1  # one theatre per watch; add another watch for another theatre


def district_problem(movie_id: Optional[str], venue_ids: list[str],
                     date_from: Optional[date], date_to: Optional[date],
                     language: Optional[str] = None, screens: Optional[list[str]] = None) -> Optional[str]:
    """Why a District watch is incomplete, or None if it has everything it needs."""
    if not (movie_id or "").strip():
        return "District watches need a movie picked from the list"
    if not date_from or not date_to:
        return "District watches need a ticketing date"
    if date_from != date_to:
        return "District watches need a single ticketing date"
    if not venue_ids:
        return "District watches need at least one theatre"
    if len(venue_ids) > DISTRICT_MAX_THEATRES:
        return (f"District watches can check at most {DISTRICT_MAX_THEATRES} theatre"
                f"{'' if DISTRICT_MAX_THEATRES == 1 else 's'}. Add another watch for another theatre.")
    for s in screens or []:
        if ":" not in s or s.split(":", 1)[0] not in venue_ids:
            return "Each screen must belong to one of the chosen theatres"
    return None


class WatchCreate(BaseModel):
    source: str = "district"
    city_code: str = Field(min_length=1)
    city_name: Optional[str] = None
    movie_query: str = Field(min_length=1)
    movie_id: Optional[str] = None
    movie_name: Optional[str] = None
    venue_ids: list[str] = []
    formats: list[str] = []
    language: Optional[str] = None
    screens: list[str] = Field(default=[], max_length=40)
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    poll_seconds: Optional[int] = Field(default=None, ge=15, le=3600)

    @model_validator(mode="after")
    def _dates(self):
        if self.date_from and self.date_to and self.date_to < self.date_from:
            raise ValueError("date_to is before date_from")
        if self.source == "district":
            self.date_to = self.date_to or self.date_from
            # District watches pick real screens instead of format names.
            self.formats = []
            self.language = (self.language or "").strip() or None
            problem = district_problem(self.movie_id, self.venue_ids, self.date_from, self.date_to,
                                       self.language, self.screens)
            if problem:
                raise ValueError(problem)
        return self


class WatchUpdate(BaseModel):
    active: Optional[bool] = None
    venue_ids: Optional[list[str]] = None
    formats: Optional[list[str]] = None
    language: Optional[str] = None
    screens: Optional[list[str]] = Field(default=None, max_length=40)
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    poll_seconds: Optional[int] = Field(default=None, ge=15, le=3600)


# Changing any of these starts a fresh baseline, so a wider filter does not report
# shows that already existed as "new".
FILTER_FIELDS = {"venue_ids", "formats", "language", "screens", "date_from", "date_to"}
