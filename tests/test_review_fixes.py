"""Fixes after the second checklist review: proxies and secure cookies, API bodies, one-time codes, command models, cancelling
jobs, clean-up while running, and what a viewer may ask for."""
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from drollery import access, accounts, db, pipeline, providers, security
from drollery.config import Provider

from conftest import PASSWORD, pause_workers
from test_api_tasks import png

ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------ reverse proxy

def test_a_trusted_proxy_network_keeps_visitors_apart(client):
    from fastapi.testclient import TestClient
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    from drollery.main import app
    proxied = TestClient(ProxyHeadersMiddleware(app, trusted_hosts="172.16.0.0/12"), client=("172.18.0.1", 5000), follow_redirects=False)
    for n in range(security.ip_throttle.limit):
        proxied.post("/login", data={"username": f"x{n}", "password": "nope"}, headers={"X-Forwarded-For": "203.0.113.9"})
    r = proxied.post("/login", data={"username": "admin", "password": PASSWORD},
                     headers={"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"})
    assert r.status_code == 303 and "; secure" in r.headers["set-cookie"].lower()


def _cookies(response):
    return [c.lower() for c in response.headers.get_list("set-cookie")]


def test_cookies_are_secure_on_the_https_public_address_and_nowhere_else(client):
    accounts.set_setting("public_url", "https://memes.example.org")
    login = {"username": "admin", "password": PASSWORD}
    public = client.post("/login", data=login, headers={"host": "memes.example.org"}, follow_redirects=False)
    assert _cookies(public) and all("; secure" in c for c in _cookies(public))
    chosen = client.post("/language", data={"language": "de"}, headers={"host": "memes.example.org"}, follow_redirects=False)
    assert _cookies(chosen) and all("; secure" in c for c in _cookies(chosen))      # also cookies set without the request at hand
    at_home = client.post("/login", data=login, headers={"host": "nas:8080"}, follow_redirects=False)
    assert _cookies(at_home) and not any("; secure" in c for c in _cookies(at_home))      # http at home still signs in


# ------------------------------------------------------------ accounts

def test_an_old_password_hash_is_redone_at_sign_in(client, monkeypatch):
    user = accounts.get_user_by_name("admin")
    monkeypatch.setattr(security, "SCRYPT_P", 5)
    assert security.needs_rehash(user["password_hash"])
    client.post("/login", data={"username": "admin", "password": PASSWORD})
    new = accounts.get_user_by_name("admin")["password_hash"]
    assert new.split("$")[1:4] == ["16384", "8", "5"] and security.verify_password(PASSWORD, new)


def test_a_one_time_code_counts_once_also_for_two_requests_at_once(client):
    uid = accounts.get_user_by_name("admin")["id"]
    secret = security.new_totp_secret()
    codes = accounts.enable_2fa(uid, secret, 0)
    seen_by_both = accounts.get_user(uid)                       # both requests read the account before either wrote
    code = security._hotp(secret, int(time.time() // 30))
    assert accounts.check_second_factor(seen_by_both, code) and not accounts.check_second_factor(seen_by_both, code)
    assert accounts.use_backup_code(uid, codes[0]) and not accounts.use_backup_code(uid, codes[0])


def test_a_viewer_cannot_start_an_online_lookup():
    assert not access.allowed("viewer", "GET", "/api/v1/items/3/lookup")
    assert access.allowed("editor", "GET", "/api/v1/items/3/lookup")


@pytest.mark.parametrize("body", ["[1]", "{x", "7"])
def test_the_api_says_422_to_a_body_that_is_not_an_object(client, body):
    item = client.post("/api/v1/items", files={"file": ("a.png", png(5), "image/png")}).json()["id"]
    for method, url in (("POST", f"/api/v1/items/{item}/shares"), ("POST", f"/api/v1/items/{item}/trim"), ("POST", "/api/v1/ingest"),
                        ("PATCH", f"/api/v1/items/{item}"), ("PUT", f"/api/v1/items/{item}/card")):
        assert client.request(method, url, content=body).status_code == 422, url


# ------------------------------------------------------------ command models

def test_a_command_model_needs_the_opt_in_also_when_it_is_already_stored(client, tmp_path):
    form = {"name": "cmd", "type": "command", "command": "echo {input}"}
    r = client.post("/settings/ai/models", data=form)
    assert r.status_code == 422 and "allow_command_models" in r.text and accounts.list_models() == []
    with pytest.raises(providers.ProviderError, match="switched off"):
        providers.transcribe(Provider(type="command", command="echo {input}", ui_defined=True), tmp_path / "a.mp3")
    assert providers.transcribe(Provider(type="command", command="echo {input}"), tmp_path / "a.mp3")      # from config.toml


# ------------------------------------------------------------ cancelling

def _job(type_, payload="{}"):
    with db.tx() as c:
        return db.enqueue(c, type_, None, payload)


def _row(job_id):
    with db.tx() as c:
        return dict(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def test_a_queued_job_can_be_cancelled_and_retried(client, monkeypatch):
    pause_workers(monkeypatch)
    job = _job("describe")
    assert f"/jobs/{job}/cancel" in client.get("/jobs").text
    assert "Job cancelled" in client.post(f"/jobs/{job}/cancel").text
    assert (_row(job)["status"], _row(job)["error"]) == ("failed", "Cancelled")
    assert db.retry_job(job) and _row(job)["status"] == "queued"


def test_cancelling_a_running_job_ends_its_program_and_the_ones_that_started(client, monkeypatch, tmp_path):
    pause_workers(monkeypatch)
    alive = tmp_path / "child-finished"
    child = f"import time, pathlib; time.sleep(3); pathlib.Path({str(alive)!r}).write_text('x')"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    monkeypatch.setitem(pipeline.HANDLERS, "fetch", lambda job: pipeline._run_tool([sys.executable, "-c", parent], 60))
    job = _job("fetch")
    claimed = db.claim_job()
    worker = threading.Thread(target=pipeline.run_job, args=(claimed,))
    worker.start()
    for _ in range(200):
        if job in pipeline._tools:
            break
        time.sleep(0.02)
    time.sleep(0.5)
    started = time.time()
    assert pipeline.cancel_job(job)
    worker.join(timeout=10)
    assert not worker.is_alive() and time.time() - started < 2
    assert (_row(job)["status"], _row(job)["error"]) == ("failed", "Cancelled")
    time.sleep(3.5)
    assert not alive.exists() and job not in pipeline._cancelled and job not in pipeline._tools


def test_a_finished_or_uncancellable_job_is_left_alone(client, monkeypatch):
    pause_workers(monkeypatch)
    job = _job("describe")
    db.claim_job()
    assert not pipeline.cancel_job(job) and _row(job)["status"] == "running"
    db.finish_job(job, None, 3, 1)
    assert not pipeline.cancel_job(job) and _row(job)["status"] == "done"


# ------------------------------------------------------------ small things

def test_expired_sign_ins_are_removed_while_running(client):
    uid = accounts.get_user_by_name("admin")["id"]
    token = accounts.create_session(uid)
    with db.tx() as c:
        c.execute("UPDATE sessions SET expires_at=1 WHERE token_hash=?", (security.token_hash(token),))
    db.purge_expired()
    with db.tx() as c:
        assert not c.execute("SELECT 1 FROM sessions WHERE token_hash=?", (security.token_hash(token),)).fetchone()


def test_the_code_fields_load_the_script_that_sends_a_pasted_code(client):
    assert "/static/otp.js" in client.get("/settings/security").text
    assert "requestSubmit" in (ROOT / "src" / "drollery" / "static" / "otp.js").read_text()


def test_the_settings_tabs_are_grouped(client):
    page = client.get("/settings/profile").text
    assert page.count('class="tabgroup"') == 3


def test_the_example_privacy_notice_and_the_cookie_table_are_complete(client):
    page = client.get("/settings/privacy").text
    for word in ("Speicherdauer", "KI:", "Datenübertragbarkeit", "Aufsichtsbehörde"):
        assert word in page
    readme = (ROOT / "README.md").read_text()
    for name in ("drollery_session", "drollery_pending", "drollery_lang", "drollery_flash", "drollery_undo", "drollery_embed",
                 "drollery.theme", "drollery.accent", "drollery.style", "drollery.scroll", "drollery.resume"):
        assert name in readme, name


def test_a_job_stopped_by_a_shutdown_is_queued_again_at_the_next_start(client, monkeypatch):
    pause_workers(monkeypatch)
    monkeypatch.setitem(pipeline.HANDLERS, "fetch", lambda job: pipeline._run_tool([sys.executable, "-c", "import time; time.sleep(30)"], 60))
    job = _job("fetch")
    worker = threading.Thread(target=pipeline.run_job, args=(db.claim_job(),))
    worker.start()
    for _ in range(200):
        if job in pipeline._tools:
            break
        time.sleep(0.02)
    try:
        pipeline.stop_tools()
        worker.join(timeout=10)
        assert not worker.is_alive() and _row(job)["status"] == "running"
        db.init()
        assert _row(job)["status"] == "queued"
    finally:
        pipeline.resume_tools()


def test_a_share_page_sets_no_cookie(client):
    item = client.post("/api/v1/items", files={"file": ("a.png", png(6), "image/png")}).json()["id"]
    url = client.post(f"/api/v1/items/{item}/shares", json={}).json()["url"]
    client.cookies.clear()
    r = client.get(url[url.index("/s/"):])
    assert r.status_code == 200 and "set-cookie" not in r.headers
