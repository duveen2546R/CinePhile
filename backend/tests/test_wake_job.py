"""The Supabase job that wakes a sleeping host (scripts/wake_job.py)."""

import pytest

from scripts import wake_job


@pytest.mark.parametrize("address", ["https://my-app.onrender.com", " https://my-app.onrender.com/ ",
                                     "https://my-app.onrender.com/api/health"])
def test_health_url(address):
    assert wake_job.health_url(address) == "https://my-app.onrender.com/api/health"


@pytest.mark.parametrize("address", ["", "my-app.onrender.com", "http://my-app.onrender.com",
                                     "https://", "https://u:p@my-app.onrender.com",
                                     "https://my-app.onrender.com/?a=1", "https://my-app.onrender.com/other"])
def test_other_addresses_are_refused(address):
    with pytest.raises(ValueError):
        wake_job.health_url(address)


def test_command_quotes_the_address_and_outlasts_a_cold_start():
    cmd = wake_job.ping_command("https://a.example/x'y")
    assert "'https://a.example/x''y'" in cmd
    assert wake_job.TIMEOUT_MS >= 60_000 and str(wake_job.TIMEOUT_MS) in cmd


def test_bad_arguments_never_reach_the_database(monkeypatch):
    monkeypatch.setattr(wake_job.psycopg, "connect", lambda *a, **k: pytest.fail("connected"))
    for argv in ([], ["--nope"], ["http://plain.example"], ["https://a.example", "--remove"]):
        assert wake_job.main(argv) == 2
