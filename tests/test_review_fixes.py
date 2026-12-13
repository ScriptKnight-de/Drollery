"""Fixes after the second checklist review: proxies and secure cookies, API bodies, one-time codes, command models, cancelling
jobs, clean-up while running, and what a viewer may ask for."""

from drollery import accounts, security

from conftest import PASSWORD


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
