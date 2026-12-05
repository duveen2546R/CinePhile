"""Request bodies for the API."""

from datetime import date
from typing import Optional

from pydantic import BaseModel, Field, model_validator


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
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    poll_seconds: Optional[int] = Field(default=None, ge=15, le=3600)

    @model_validator(mode="after")
    def _dates(self):
        if self.date_from and self.date_to and self.date_to < self.date_from:
            raise ValueError("date_to is before date_from")
        return self


class WatchUpdate(BaseModel):
    active: Optional[bool] = None
    venue_ids: Optional[list[str]] = None
    formats: Optional[list[str]] = None
    language: Optional[str] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    poll_seconds: Optional[int] = Field(default=None, ge=15, le=3600)


# Changing any of these starts a fresh baseline, so a wider filter does not report
# shows that already existed as "new".
FILTER_FIELDS = {"venue_ids", "formats", "language", "date_from", "date_to"}
