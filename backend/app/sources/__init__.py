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
    }
    # Off by default: BookMyShow refuses cloud-server IPs (see bookmyshow_proxy_url). While
    # off it isn't offered on the site, can't be picked for a watch and is never fetched.
    if settings.enable_bookmyshow:
        adapters["bookmyshow"] = BookMyShowAdapter(min_interval=settings.source_min_interval_seconds,
                                                   proxy=settings.bookmyshow_proxy_url)
    if settings.enable_fake_source:
        adapters["fake"] = FakeAdapter()
    return adapters


def adapters() -> dict[str, SourceAdapter]:
    if not _adapters:
        _adapters.update(_build())
    return _adapters


def get_adapter(name: str) -> SourceAdapter | None:
    return adapters().get(name)


def capabilities(name: str) -> frozenset[str]:
    """What a source can do (see base.STRICT_WATCH etc.), whether or not it's switched on."""
    a = _adapters.get(name)
    if a is not None:
        return frozenset(getattr(a, "capabilities", ()))
    from .bookmyshow import BookMyShowAdapter
    from .district import DistrictAdapter
    cls = {"district": DistrictAdapter, "bookmyshow": BookMyShowAdapter}.get(name)
    return frozenset(getattr(cls, "capabilities", ())) if cls else frozenset()


def label(name: str) -> str:
    a = _adapters.get(name)
    return getattr(a, "label", None) or {"district": "District", "bookmyshow": "BookMyShow"}.get(name, name.title())


def set_adapters(new: dict[str, SourceAdapter]) -> None:
    """Replace the registry (used by tests)."""
    _adapters.clear()
    _adapters.update(new)


async def close_all() -> None:
    for a in list(_adapters.values()):
        await a.aclose()
