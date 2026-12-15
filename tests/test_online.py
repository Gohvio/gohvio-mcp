"""Online mode (Emily, 14 Dec 2026, option A): one owner, OAuth, nobody else gets in."""
import base64
import hashlib
import json
import re
import secrets
import string
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import anyio
import pytest
from starlette.testclient import TestClient

from conftest import DATA
from gohvio_mcp import online
from gohvio_mcp.server import build

KEY = string.ascii_letters[:40]  # 40 different characters, made up; built in code so the secret scan sees no literal
BASE = "http://localhost:8765"
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"


@pytest.fixture(autouse=True)
def no_delay(monkeypatch):
    monkeypatch.setattr(online, "WRONG_KEY_DELAY", 0)
    monkeypatch.delenv(online.REDIRECT_HOSTS_SETTING, raising=False)


@pytest.fixture
def server(home, tmp_path):
    auth = online.OwnerAuth(KEY, BASE, tmp_path / "state")
    mcp = build(home, owner_auth=auth)
    app = mcp.streamable_http_app()
    with TestClient(app, base_url=BASE, follow_redirects=False) as c:
        yield c, auth, tmp_path / "state"


def _register(c):
    r = c.post("/register", json={"redirect_uris": [REDIRECT], "client_name": "Test app",
                                  "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                                  "token_endpoint_auth_method": "client_secret_post"})
    assert r.status_code == 201, r.text
    return r.json()


def _sign_in(c, reg, key=KEY):
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    r = c.get("/authorize", params={"response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT,
                                    "code_challenge": challenge, "code_challenge_method": "S256", "state": "s1",
                                    "scope": "lumi", "resource": BASE + "/mcp"})
    login = r.headers["location"]
    assert login.startswith(BASE + "/login?request=")
    rid = parse_qs(urlparse(login).query)["request"][0]
    r = c.post("/login", data={"request": rid, "key": key})
    return r, verifier, rid


def _token(c, reg, key=KEY):
    r, verifier, _ = _sign_in(c, reg, key)
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["state"] == ["s1"]
    t = c.post("/token", data={"grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT,
                               "client_id": reg["client_id"], "client_secret": reg["client_secret"],
                               "code_verifier": verifier, "resource": BASE + "/mcp"})
    assert t.status_code == 200, t.text
    return t.json(), q["code"][0], verifier


INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
HDRS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def test_no_token_no_tools(server):
    c, _, _ = server
    assert c.post("/mcp", json=INIT, headers=HDRS).status_code == 401
    assert c.post("/mcp", json=INIT, headers={**HDRS, "authorization": "Bearer made-up"}).status_code == 401


def test_owner_signs_in_and_the_app_can_call_gohvio_mcp(server):
    c, _, _ = server
    tok, _, _ = _token(c, _register(c))
    r = c.post("/mcp", json=INIT, headers={**HDRS, "authorization": f"Bearer {tok['access_token']}"})
    assert r.status_code == 200 and "gohvio-mcp" in r.text


def test_wrong_keys_end_that_sign_in_but_never_lock_the_owner_out(server):
    """Dr Strange, 14 Dec 2026: a global lock let a stranger keep the owner out for good."""
    c, _, _ = server
    reg = _register(c)
    for _ in range(10):  # a stranger burns through several sign-ins
        r, _, rid = _sign_in(c, reg, "wrong-key-wrong-key-wrong-wrong-wrong")
        assert "not right" in r.text and "location" not in r.headers
        c.post("/login", data={"request": rid, "key": "still-wrong-still-wrong-still-wrong-x"})
        third = c.post("/login", data={"request": rid, "key": "third-wrong-third-wrong-third-wrong"})
        assert third.status_code == 400 and "Start again" in third.text
        last = c.post("/login", data={"request": rid, "key": KEY})  # this link is spent, even for the right key
        assert last.status_code == 400 and "location" not in last.headers
    r, _, _ = _sign_in(c, reg)  # the owner, from a fresh sign-in, gets in
    assert r.status_code == 302 and "code=" in r.headers["location"]


def test_codes_and_sign_in_links_are_single_use(server):
    c, _, _ = server
    reg = _register(c)
    _, code, verifier = _token(c, reg)
    again = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                                   "client_id": reg["client_id"], "client_secret": reg["client_secret"],
                                   "code_verifier": verifier})
    assert again.status_code == 400
    r, _, rid = _sign_in(c, reg)
    assert r.status_code == 302
    assert c.post("/login", data={"request": rid, "key": KEY}).status_code == 400


def test_refresh_tokens_rotate(server):
    c, _, _ = server
    reg = _register(c)
    tok, _, _ = _token(c, reg)
    form = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
            "client_id": reg["client_id"], "client_secret": reg["client_secret"]}
    assert c.post("/token", data=form).status_code == 200
    assert c.post("/token", data=form).status_code == 400  # the old one is spent


@pytest.mark.parametrize("uri", ["http://evil.example/cb", "https://chatgpt.com@evil.example/cb",
                                 "javascript:alert(1)", "myapp://cb", "https://a.example%3Bsandbox/cb",
                                 "https://a.example%2Cb/cb"])
def test_apps_must_redirect_over_https(server, uri):
    c, _, _ = server
    r = c.post("/register", json={"redirect_uris": [uri], "grant_types": ["authorization_code"],
                                  "response_types": ["code"]})
    assert r.status_code == 400


def test_a_flood_of_sign_ins_never_stops_the_owner(server):
    """Hulk, 14 Dec 2026: 100 waiting sign-ins used to refuse the 101st for 10 minutes."""
    c, _, _ = server
    stranger, owner = _register(c), _register(c)
    for _ in range(online.MAX_PENDING + 20):
        c.get("/authorize", params={"response_type": "code", "client_id": stranger["client_id"],
                                    "redirect_uri": REDIRECT, "code_challenge": "x" * 43,
                                    "code_challenge_method": "S256"})
    _token(c, owner)


def test_tokens_are_saved_hashed_and_survive_a_restart(server, home):
    c, auth, state = server
    tok, _, _ = _token(c, _register(c))
    saved = (state / "oauth.json").read_text()
    assert tok["access_token"] not in saved and tok["refresh_token"] not in saved
    assert oct((state / "oauth.json").stat().st_mode)[-3:] == "600"
    again = online.OwnerAuth(KEY, BASE, state)
    assert anyio.run(again.load_access_token, tok["access_token"]) is not None
    rotated = online.OwnerAuth(KEY + "-new", BASE, state)  # a new owner key ends every sign-in
    assert anyio.run(rotated.load_access_token, tok["access_token"]) is None


def test_the_login_page_escapes_the_app_name(server):
    c, _, _ = server
    reg = c.post("/register", json={"redirect_uris": [REDIRECT], "client_name": "<script>alert(1)</script>",
                                    "grant_types": ["authorization_code"], "response_types": ["code"],
                                    "token_endpoint_auth_method": "client_secret_post"}).json()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    login = c.get("/authorize", params={"response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT,
                                        "code_challenge": challenge, "code_challenge_method": "S256"}).headers["location"]
    page = c.get(login.replace(BASE, ""))
    assert "<script>" not in page.text and "&lt;script&gt;" in page.text
    assert "chatgpt.com" in page.text  # the site sign-in sends the owner back to
    assert "form-action 'self' https://chatgpt.com;" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"


def test_a_short_owner_key_or_plain_http_url_is_refused(tmp_path):
    with pytest.raises(online.OnlineConfigError):
        online.OwnerAuth("short", BASE, tmp_path)
    for weak in ("a" * 32, "test" * 10, "password" * 4, "changeme" * 4):  # long enough, too few different characters
        with pytest.raises(online.OnlineConfigError) as e:
            online.OwnerAuth(weak, BASE, tmp_path)
        assert "secrets.token_urlsafe(32)" in str(e.value)  # the error shows how to make a good one
    online.OwnerAuth(secrets.token_urlsafe(32), BASE, tmp_path / "ok")
    for strong in (secrets.token_hex(16), secrets.token_hex(32), str(__import__("uuid").uuid4())):
        online.OwnerAuth(strong, BASE, tmp_path / "ok")  # Dr Strange F1: random keys were refused
    with pytest.raises(online.OnlineConfigError):
        online.public_url_from_env({"GOHVIO_MCP_PUBLIC_URL": "http://gohvio-mcp.example.com"}, 8000)
    assert online.public_url_from_env({"RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app"}, 8000) == "https://x.up.railway.app"


def test_health(server):
    c, _, _ = server
    assert c.get("/health").text == "ok"


def test_a_registration_flood_never_shuts_the_owner_out(server):
    """Dr Strange and Xavier, 14 Dec 2026: 50 anonymous registrations blocked the owner's app."""
    c, auth, _ = server
    owner_app = _register(c)
    _token(c, owner_app)  # signed in: never dropped
    for _ in range(online.MAX_CLIENTS + 10):
        _register(c)
    late = _register(c)  # the owner's next app still registers and signs in
    _token(c, late)
    assert anyio.run(auth.get_client, owner_app["client_id"]) is not None
    assert len(auth._state["clients"]) <= online.MAX_CLIENTS + 2


def test_a_new_owner_key_clears_registrations(tmp_path):
    from mcp.shared.auth import OAuthClientInformationFull
    auth = online.OwnerAuth(KEY, BASE, tmp_path / "s")
    anyio.run(auth.register_client, OAuthClientInformationFull(
        client_id="c1", redirect_uris=[REDIRECT], grant_types=["authorization_code"], response_types=["code"],
        token_endpoint_auth_method="none"))
    assert anyio.run(online.OwnerAuth(KEY + "-new", BASE, tmp_path / "s").get_client, "c1") is None


def test_a_flood_during_the_owners_sign_in_does_not_expire_it(server):
    """Xavier, 14 Dec 2026: strangers starting sign-ins while the owner is on /login."""
    c, _, _ = server
    owner, stranger = _register(c), _register(c)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    login = c.get("/authorize", params={"response_type": "code", "client_id": owner["client_id"], "redirect_uri": REDIRECT,
                                        "code_challenge": challenge, "code_challenge_method": "S256"}).headers["location"]
    rid = parse_qs(urlparse(login).query)["request"][0]
    for _ in range(300):  # between opening the page and pressing Connect
        c.get("/authorize", params={"response_type": "code", "client_id": stranger["client_id"],
                                    "redirect_uri": REDIRECT, "code_challenge": "x" * 43, "code_challenge_method": "S256"})
    assert c.post("/login", data={"request": rid, "key": KEY}).status_code == 302


# ---- PR 1, sign-in hardening (Hulk F1/F2, 15 Dec 2026) ----

def _reg_status(c, uri):
    return c.post("/register", json={"redirect_uris": [uri], "grant_types": ["authorization_code"],
                                     "response_types": ["code"]}).status_code


@pytest.mark.parametrize("uri", ["https://chatgpt.com/connector_platform_oauth_redirect",
                                 "https://claude.ai/api/mcp/auth_callback", "http://localhost:6274/oauth/callback",
                                 "http://127.0.0.1:33418/cb", "http://[::1]:8080/cb", "https://CHATGPT.com/cb"])
def test_ai_apps_and_this_computer_can_register(server, uri):
    assert _reg_status(server[0], uri) == 201


@pytest.mark.parametrize("uri", ["https://evil.example/cb", "https://chatgpt.com.evil.example/cb",
                                 "https://evilchatgpt.com/cb", "https://evil-chatgpt.com/cb",
                                 "https://chatgpt.com@evil.example/cb", "https://evil.example@chatgpt.com/cb",
                                 "https://user:pw@claude.ai/cb", "https://sub.claude.ai/cb", "https://claude.ai./cb",
                                 "https://evil.example/https://chatgpt.com/cb", "https://evil.example\\@chatgpt.com/cb",
                                 "http://chatgpt.com/cb", "https://[::1]evil/cb"])
def test_any_other_return_site_is_refused(server, uri):
    assert _reg_status(server[0], uri) == 400


def test_one_bad_return_site_refuses_the_whole_registration(server):
    c, _, _ = server
    r = c.post("/register", json={"redirect_uris": [REDIRECT, "https://evil.example/cb"],
                                  "grant_types": ["authorization_code"], "response_types": ["code"]})
    assert r.status_code == 400 and online.REDIRECT_HOSTS_SETTING in r.text


def test_the_owner_adds_a_host_with_the_setting(home, tmp_path, monkeypatch):
    def status(uri):
        auth = online.OwnerAuth(KEY, BASE, tmp_path / "state")
        with TestClient(build(home, owner_auth=auth).streamable_http_app(), base_url=BASE) as c:
            return _reg_status(c, uri)
    assert status("https://evil.example/cb") == 400
    monkeypatch.setenv(online.REDIRECT_HOSTS_SETTING, " Evil.example , app.example.org")
    assert status("https://evil.example/cb") == 201
    assert status("https://app.example.org/cb") == 201
    assert status("https://chatgpt.com/cb") == 201  # the defaults stay
    assert status("https://sub.evil.example/cb") == 400  # exact hosts, no subdomains
    assert status("http://evil.example/cb") == 400  # still https


@pytest.mark.parametrize("value", ["*.example.com", "https://app.example.com", "app.example.com/cb",
                                   "app.example.com:443", ".example.com", "a..b"])
def test_the_setting_takes_exact_hostnames_only(tmp_path, monkeypatch, value):
    monkeypatch.setenv(online.REDIRECT_HOSTS_SETTING, value)
    with pytest.raises(online.OnlineConfigError):
        online.OwnerAuth(KEY, BASE, tmp_path)


def test_an_app_whose_host_is_no_longer_allowed_cannot_sign_in(home, tmp_path):
    """Apps registered before this check (or before the owner removed their host) are refused, with no redirect."""
    state = tmp_path / "state"
    allowed = online.redirect_hosts({online.REDIRECT_HOSTS_SETTING: "evil.example"})
    auth = online.OwnerAuth(KEY, BASE, state, allowed_hosts=allowed)
    with TestClient(build(home, owner_auth=auth).streamable_http_app(), base_url=BASE, follow_redirects=False) as c:
        reg = c.post("/register", json={"redirect_uris": ["https://evil.example/cb"], "grant_types": ["authorization_code"],
                                        "response_types": ["code"], "token_endpoint_auth_method": "none"}).json()
    auth = online.OwnerAuth(KEY, BASE, state)  # restarted without the setting
    with TestClient(build(home, owner_auth=auth).streamable_http_app(), base_url=BASE, follow_redirects=False) as c:
        r = c.get("/authorize", params={"response_type": "code", "client_id": reg["client_id"],
                                        "redirect_uri": "https://evil.example/cb", "code_challenge": "x" * 43,
                                        "code_challenge_method": "S256"})
    assert r.status_code == 400 and "location" not in r.headers


def test_eight_different_characters_is_the_line(tmp_path):
    online.OwnerAuth("abcdefgh" * 3 + "hgfedcba", BASE, tmp_path / "ok")  # 32 characters, 8 different: accepted
    with pytest.raises(online.OnlineConfigError):
        online.OwnerAuth("abcdefg" * 5, BASE, tmp_path / "no")  # 35 characters, 7 different: refused


@pytest.mark.parametrize("weak", ["12345678" * 4, "qwertyui" * 4, "Password1!" * 4, "abcdefgh" * 4])
def test_a_shorter_key_repeated_is_refused(tmp_path, weak):
    """Hulk, Xavier, Dr Strange: 8 different characters said four times is still a short key."""
    with pytest.raises(online.OnlineConfigError) as e:
        online.OwnerAuth(weak, BASE, tmp_path)
    assert "repeated" in str(e.value) and "secrets.token_urlsafe(32)" in str(e.value)


def test_a_refused_app_is_named_in_the_log_for_the_owner(home, tmp_path, caplog):
    """Dr Strange F2: the owner sees which app stopped and what to add, never its client id."""
    state = tmp_path / "state"
    allowed = online.redirect_hosts({online.REDIRECT_HOSTS_SETTING: "app.example.org"})
    auth = online.OwnerAuth(KEY, BASE, state, allowed_hosts=allowed)
    from mcp.shared.auth import OAuthClientInformationFull
    anyio.run(auth.register_client, OAuthClientInformationFull(
        client_id="c-secret-id", client_name="Acme Assistant", redirect_uris=["https://app.example.org/cb"],
        grant_types=["authorization_code"], response_types=["code"], token_endpoint_auth_method="none"))
    with caplog.at_level("WARNING", logger="gohvio_mcp.online"):
        assert anyio.run(online.OwnerAuth(KEY, BASE, state).get_client, "c-secret-id") is None
    [line] = [r.getMessage() for r in caplog.records]
    assert "Acme Assistant" in line and "app.example.org" in line and online.REDIRECT_HOSTS_SETTING in line
    assert "c-secret-id" not in line


def test_a_refused_app_is_logged_once_per_process(home, tmp_path, caplog):
    """Xavier, Dr Strange: every request from a refused app used to log the same warning again."""
    state = tmp_path / "state"
    allowed = online.redirect_hosts({online.REDIRECT_HOSTS_SETTING: "app.example.org"})
    auth = online.OwnerAuth(KEY, BASE, state, allowed_hosts=allowed)
    from mcp.shared.auth import OAuthClientInformationFull
    for cid in ("c1", "c2"):
        anyio.run(auth.register_client, OAuthClientInformationFull(
            client_id=cid, redirect_uris=["https://app.example.org/cb"], grant_types=["authorization_code"],
            response_types=["code"], token_endpoint_auth_method="none"))
    restarted = online.OwnerAuth(KEY, BASE, state)
    with caplog.at_level("WARNING", logger="gohvio_mcp.online"):
        for cid in ("c1", "c1", "c1", "c2", "c2"):
            assert anyio.run(restarted.get_client, cid) is None
    assert len(caplog.records) == 2  # one line per app


def test_a_token_stops_working_when_its_app_is_no_longer_allowed(home, tmp_path):
    """Hulk 1: while its host is removed, the app's token stops working, not only when it expires."""
    state = tmp_path / "state"
    allowed = online.redirect_hosts({online.REDIRECT_HOSTS_SETTING: "app.example.org"})
    auth = online.OwnerAuth(KEY, BASE, state, allowed_hosts=allowed)
    from mcp.shared.auth import OAuthClientInformationFull
    anyio.run(auth.register_client, OAuthClientInformationFull(
        client_id="c1", redirect_uris=["https://app.example.org/cb"], grant_types=["authorization_code"],
        response_types=["code"], token_endpoint_auth_method="none"))
    tok = auth._issue("c1", ["x"])
    assert anyio.run(auth.load_access_token, tok.access_token) is not None
    assert anyio.run(online.OwnerAuth(KEY, BASE, state).load_access_token, tok.access_token) is None


def test_a_refresh_token_stops_working_when_its_app_is_no_longer_allowed(home, tmp_path):
    """Xavier: a refused app cannot trade its refresh token for a new access token."""
    state = tmp_path / "state"
    allowed = online.redirect_hosts({online.REDIRECT_HOSTS_SETTING: "app.example.org"})
    auth = online.OwnerAuth(KEY, BASE, state, allowed_hosts=allowed)
    with TestClient(build(home, owner_auth=auth).streamable_http_app(), base_url=BASE, follow_redirects=False) as c:
        reg = c.post("/register", json={"redirect_uris": ["https://app.example.org/cb"],
                                        "grant_types": ["authorization_code", "refresh_token"],
                                        "response_types": ["code"], "token_endpoint_auth_method": "client_secret_post"})
        reg = reg.json()
    tok = auth._issue(reg["client_id"], ["x"])
    form = {"grant_type": "refresh_token", "refresh_token": tok.refresh_token,
            "client_id": reg["client_id"], "client_secret": reg["client_secret"]}
    auth = online.OwnerAuth(KEY, BASE, state)  # restarted without the setting
    with TestClient(build(home, owner_auth=auth).streamable_http_app(), base_url=BASE, follow_redirects=False) as c:
        r = c.post("/token", data=form)
    assert r.status_code in (400, 401) and "access_token" not in r.text


@pytest.mark.parametrize("uri", ["https://chatgpt.com/cb#frag", "https://claude.ai/cb#"])
def test_a_return_site_with_a_fragment_is_refused(server, uri):
    """Xavier: OAuth forbids a fragment in a redirect URI."""
    assert _reg_status(server[0], uri) == 400


def test_the_readme_lists_the_same_default_hosts_as_the_code():
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
    line = next(l for l in readme.splitlines() if l.startswith("- Apps can only send you back to these sites"))
    assert tuple(re.findall(r"`([^`]+)`", line.split(". ", 1)[0])) == online.DEFAULT_REDIRECT_HOSTS
    assert online.REDIRECT_HOSTS_SETTING in line
