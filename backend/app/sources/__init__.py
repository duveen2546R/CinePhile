"""Registry of available ticketing sources."""

from __future__ import annotations

from ..config import settings
from .base import SourceAdapter

_adapters: dict[str, SourceAdapter] = {}


def _build() -> dict[str, SourceAdapter]:
    from .bookmyshow import BookMyShowAdapter
    from .district import DistrictAdapter
    from .fake import FakeAdapter

    # Keep District as the default for existing users.
    adapters: dict[str, SourceAdapter] = {
        "district": DistrictAdapter(min_interval=settings.source_min_interval_seconds),
        "bookmyshow": BookMyShowAdapter(min_interval=settings.source_min_interval_seconds,
                                       proxy_url=settings.bookmyshow_proxy_url.get_secret_value()),
    }
    if settings.enable_fake_source:
        adapters["fake"] = FakeAdapter()
    return adapters


def adapters() -> dict[str, SourceAdapter]:
    if not _adapters:
        _adapters.update(_build())
    return _adapters


def get_adapter(name: str) -> SourceAdapter | None:
    return adapters().get(name)


def set_adapters(new: dict[str, SourceAdapter]) -> None:
    """Replace the registry (used by tests)."""
    _adapters.clear()
    _adapters.update(new)


async def close_all() -> None:
    for a in list(_adapters.values()):
        await a.aclose()
