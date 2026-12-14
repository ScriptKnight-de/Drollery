"""The time zone of the app."""
from drollery import accounts, timezones
from drollery.web import _timestamp


def test_times_are_shown_in_the_chosen_zone(client):
    assert client.post("/settings/timezone", data={"timezone": "Asia/Tokyo"}).status_code == 200
    assert _timestamp(0) == "1970-01-01 09:00" and timezones.now().utcoffset().total_seconds() == 9 * 3600
    assert 'value="Asia/Tokyo" selected' in client.get("/settings/profile").text
    client.post("/settings/timezone", data={"timezone": "Mars/Olympus"})
    assert timezones.chosen() == "Asia/Tokyo"
    client.post("/settings/timezone", data={"timezone": ""})
    assert accounts.get_setting("timezone") is None


def test_only_an_admin_changes_the_zone(client):
    from conftest import PASSWORD, create_user
    create_user("ed", PASSWORD, role="editor")
    client.cookies.clear()
    client.post("/login", data={"username": "ed", "password": PASSWORD})
    client.post("/settings/timezone", data={"timezone": "Asia/Tokyo"})
    assert timezones.chosen() == ""


def test_the_automatic_backup_hour_follows_the_chosen_zone(client, monkeypatch):
    import datetime as dt
    from drollery import autobackup
    autobackup.save(True, "daily", 3, "metadata", 7)
    timezones.choose("Asia/Tokyo")
    moment = dt.datetime(2026, 11, 20, 18, 30, tzinfo=dt.timezone.utc).timestamp()      # 03:30 the next day in Tokyo
    monkeypatch.setattr(timezones.time, "time", lambda: moment)
    accounts.set_setting("autobackup.last_ok", str(moment - 3600))                        # before Tokyo's 03:00
    assert autobackup.is_due()
    timezones.choose("UTC")                                                               # there 03:00 was long ago
    assert not autobackup.is_due()
