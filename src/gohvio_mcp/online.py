"""Online mode: one business runs its own Gohvio MCP on a server it controls (Emily, 14 Dec 2026, option A).

The server is for one owner. Any MCP app (ChatGPT, Claude, ...) connects with OAuth: the app
registers itself, the owner signs in once on /login with the owner key (GOHVIO_MCP_OWNER_KEY), and
the app gets a token. Without the owner key nobody gets a token, so nobody can call a tool.

Online, guardrails are approved by a person, not the AI app (D1 = A, Emily, 15 Dec 2026): approve_guardrails
and removing an approved rule return a one-time link to /approve, where the owner enters the owner key and
their name, and the decision is bound to a fingerprint of the exact rules shown.

Nothing here sends data anywhere: tokens live in this server's state folder, stored only as
hashes, and the business's data stays on its own server and CRM.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from gohvio_rules.settings import setting

import anyio
import yaml
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
                                      RefreshToken, RegistrationError, TokenError, construct_redirect_uri)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

# Wire values from before the rename to Gohvio MCP. Changing them would sign out every connected app, so they stay.
SCOPE = "lumi"
MIN_KEY_LENGTH = 32
MIN_KEY_DISTINCT = 8              # different characters: "a" * 32 or "password" * 4 is long but guessable
GENERATE_KEY = "python3 -c \"import secrets; print(secrets.token_urlsafe(32))\""
log = logging.getLogger(__name__)
# The sites an app may send the owner back to after sign-in (exact hostnames). README "Keep it safe"
# lists the same hosts. The owner adds others with GOHVIO_MCP_REDIRECT_HOSTS.
DEFAULT_REDIRECT_HOSTS = ("chatgpt.com", "claude.ai", "localhost", "127.0.0.1", "::1")
REDIRECT_HOSTS_SETTING = "GOHVIO_MCP_REDIRECT_HOSTS"
ACCESS_TTL = 3600                 # 1 hour
REFRESH_TTL = 30 * 24 * 3600      # 30 days
CODE_TTL = 300                    # 5 minutes
PENDING_TTL = 600                 # the owner has 10 minutes to sign in
MAX_CLIENTS = 50                  # apps no one has signed in with yet (registration is open by design)
MAX_PENDING = 10_000              # sign-ins waiting for the owner; the oldest make room (a few MB at most)
MAX_PENDING_PER_APP = 5
TRIES_PER_SIGN_IN = 3             # wrong owner keys before that sign-in link stops working
WRONG_KEY_DELAY = 1.0             # seconds; with a 32+ character key, guessing is hopeless


class OnlineConfigError(Exception):
    pass


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _valid_host(host: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9.-]+", host)) or host == "::1"  # its origin goes into the CSP header


def redirect_hosts(env: Optional[Dict[str, str]] = None) -> frozenset:
    """The default hosts plus the exact hostnames in GOHVIO_MCP_REDIRECT_HOSTS (comma-separated, no wildcards)."""
    env = os.environ if env is None else env
    extra = [h.strip().lower() for h in (env.get(REDIRECT_HOSTS_SETTING) or "").split(",") if h.strip()]
    bad = [h for h in extra if not _valid_host(h) or h.startswith(".") or h.endswith(".") or ".." in h]
    if bad:
        raise OnlineConfigError(f"{REDIRECT_HOSTS_SETTING} takes exact hostnames separated by commas, for example "
                                f"app.example.com (no https://, paths, ports or wildcards; for a name with accents use its punycode "
                                f"form, xn--...). Not a hostname: {bad[0]!r}")
    return frozenset(DEFAULT_REDIRECT_HOSTS) | frozenset(extra)


def _safe_redirect(uri: str, allowed: frozenset = frozenset(DEFAULT_REDIRECT_HOSTS)) -> bool:
    """Apps must send the owner back to an allowed host, over HTTPS or to this computer (local apps)."""
    try:
        p = urlparse(uri)
        host = p.hostname
    except ValueError:
        return False
    if "#" in uri:  # OAuth forbids a fragment in a redirect URI
        return False
    if p.username is not None or p.password is not None or not host:  # https://chatgpt.com@evil.example
        return False
    if not _valid_host(host) or host not in allowed:  # exact match: chatgpt.com.evil.example is not chatgpt.com
        return False
    return p.scheme == "https" or (p.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"))


class OwnerAuth:
    """OAuth authorization server for a single owner. Implements the MCP SDK's
    OAuthAuthorizationServerProvider. State (registered apps, hashed tokens) is saved to
    `state_dir/oauth.json`, so a restart does not disconnect the apps."""

    def __init__(self, owner_key: str, public_url: str, state_dir: Path, now=time.time,
                 allowed_hosts: Optional[frozenset] = None):
        repeated = owner_key in (owner_key + owner_key)[1:-1]  # "12345678" * 4: a shorter key said again
        if len(owner_key) < MIN_KEY_LENGTH or len(set(owner_key)) < MIN_KEY_DISTINCT or repeated:
            raise OnlineConfigError(f"GOHVIO_MCP_OWNER_KEY must be at least {MIN_KEY_LENGTH} characters with at least "
                                    f"{MIN_KEY_DISTINCT} different characters, and not a shorter piece repeated, so it "
                                    f"cannot be guessed. Generate one with: {GENERATE_KEY}")
        self.allowed_hosts = redirect_hosts() if allowed_hosts is None else allowed_hosts
        self._key = owner_key.encode()
        self.public_url = public_url.rstrip("/")
        self.resource = self.public_url + "/mcp"
        self._now = now
        self._lock = threading.Lock()
        self._path = state_dir / "oauth.json"
        state_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(state_dir, 0o700)
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._codes: Dict[str, AuthorizationCode] = {}
        self._warned: set = set()  # refused apps already named in the log by this process
        self._state = self._load()

    # --- saved state -------------------------------------------------------------------------
    def _load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self._path.read_text())
        except (OSError, ValueError):
            data = {}
        data.setdefault("clients", {})
        data.setdefault("access", {})
        data.setdefault("refresh", {})
        # A new owner key ends every earlier sign-in: tokens are bound to a fingerprint of the key.
        fingerprint = hmac.new(self._key, b"lumi-online-owner", "sha256").hexdigest()
        if data.get("owner") != fingerprint:
            data.update(owner=fingerprint, clients={}, access={}, refresh={})
        return data

    def _save(self) -> None:
        now = self._now()
        for kind in ("access", "refresh"):
            self._state[kind] = {h: t for h, t in self._state[kind].items()
                                 if t.get("expires_at") is None or t["expires_at"] > now}
        tmp = self._path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self._state, f)
        os.replace(tmp, self._path)

    # --- MCP SDK provider interface ----------------------------------------------------------
    async def get_client(self, client_id: str) -> Optional[OAuthClientInformationFull]:
        raw = self._state["clients"].get(client_id)
        if not raw:
            return None
        # An app registered before its host was allowed (or after the owner removed it) cannot sign in.
        refused = [str(u) for u in raw.get("redirect_uris") or [] if not _safe_redirect(str(u), self.allowed_hosts)]
        if refused:
            if client_id in self._warned:
                return None
            self._warned.add(client_id)
            try:
                host = urlparse(refused[0]).hostname or refused[0]
            except ValueError:
                host = refused[0]
            log.warning("The app %r cannot sign in: it returns to %r, a host this server does not allow. If you use "
                        "that app, add that host to %s and redeploy.", raw.get("client_name") or "An app", host,
                        REDIRECT_HOSTS_SETTING)
            return None
        return OAuthClientInformationFull.model_validate({k: v for k, v in raw.items() if not k.startswith("_")})

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in client_info.redirect_uris or []]
        if not uris or not all(_safe_redirect(u, self.allowed_hosts) for u in uris):
            raise RegistrationError(error="invalid_redirect_uri",
                                    error_description="redirect_uris must be https (or http to this computer) on a host "
                                    f"this server allows. The server's owner adds hosts with {REDIRECT_HOSTS_SETTING}.")
        with self._lock:
            clients = self._state["clients"]
            # Anyone can register, so a flood must never shut the owner out: when the list of apps
            # nobody has signed in with is full, the oldest of them is dropped. Signed-in apps stay.
            unused = sorted((raw.get("_registered", 0), cid) for cid, raw in clients.items()
                            if not raw.get("_signed_in"))
            for _, cid in unused[:max(0, len(unused) - MAX_CLIENTS + 1)]:
                del clients[cid]
                self._pending = {k: v for k, v in self._pending.items() if v["client_id"] != cid}
            clients[client_info.client_id] = {**client_info.model_dump(mode="json", exclude_none=True),
                                              "_registered": self._now()}
            self._save()

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") != self.resource:
            raise AuthorizeError(error="invalid_request", error_description="unknown resource")
        now = self._now()
        with self._lock:
            self._pending = {k: v for k, v in self._pending.items() if v["expires_at"] > now}
            mine = sorted((v["expires_at"], k) for k, v in self._pending.items() if v["client_id"] == client.client_id)
            oldest = sorted((v["expires_at"], k) for k, v in self._pending.items())
            for _, k in mine[:max(0, len(mine) - MAX_PENDING_PER_APP + 1)] + oldest[:max(0, len(oldest) - MAX_PENDING + 1)]:
                self._pending.pop(k, None)  # never refuse: a flood must not stop the owner signing in
            request_id = secrets.token_urlsafe(32)
            self._pending[request_id] = {"client_id": client.client_id, "params": params,
                                         "expires_at": now + PENDING_TTL, "tries": 0}
        return f"{self.public_url}/login?request={request_id}"

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> Optional[AuthorizationCode]:
        code = self._codes.get(authorization_code)
        if code and code.client_id == client.client_id and code.expires_at > self._now():
            return code
        return None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        with self._lock:
            if self._codes.pop(authorization_code.code, None) is None:  # single use
                raise TokenError(error="invalid_grant", error_description="code already used")
            return self._issue(client.client_id, authorization_code.scopes)

    async def load_refresh_token(self, client: OAuthClientInformationFull,
                                 refresh_token: str) -> Optional[RefreshToken]:
        raw = self._state["refresh"].get(_hash(refresh_token))
        if not raw or raw["client_id"] != client.client_id or raw["expires_at"] <= self._now():
            return None
        return RefreshToken(token=refresh_token, client_id=raw["client_id"], scopes=raw["scopes"],
                            expires_at=raw["expires_at"], resource=self.resource, subject="owner")

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: List[str]) -> OAuthToken:
        with self._lock:
            if self._state["refresh"].pop(_hash(refresh_token.token), None) is None:  # rotated: single use
                raise TokenError(error="invalid_grant", error_description="refresh token already used")
            return self._issue(client.client_id, scopes or refresh_token.scopes)

    async def load_access_token(self, token: str) -> Optional[AccessToken]:
        raw = self._state["access"].get(_hash(token))
        if not raw or raw["expires_at"] <= self._now():
            return None
        if await self.get_client(raw["client_id"]) is None:  # its app is no longer allowed
            return None
        return AccessToken(token=token, client_id=raw["client_id"], scopes=raw["scopes"],
                           expires_at=raw["expires_at"], resource=self.resource, subject="owner")

    async def revoke_token(self, token: Any) -> None:
        with self._lock:
            h = _hash(token.token)
            self._state["access"].pop(h, None)
            self._state["refresh"].pop(h, None)
            self._save()

    def _issue(self, client_id: str, scopes: List[str]) -> OAuthToken:
        now = int(self._now())
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self._state["access"][_hash(access)] = {"client_id": client_id, "scopes": scopes,
                                                "expires_at": now + ACCESS_TTL}
        self._state["refresh"][_hash(refresh)] = {"client_id": client_id, "scopes": scopes,
                                                  "expires_at": now + REFRESH_TTL}
        self._save()
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=refresh, scope=" ".join(scopes))

    # --- owner sign-in page ------------------------------------------------------------------
    def is_owner_key(self, key: str) -> bool:
        return hmac.compare_digest(key.encode(), self._key)

    def check_owner_key(self, request_id: str, key: str) -> Optional[str]:
        """None if the key is right; otherwise why sign-in failed. After TRIES_PER_SIGN_IN wrong keys
        that sign-in link stops working. Nothing is locked for everyone, so a stranger cannot keep
        the owner out; the 32+ character key and a delay per wrong key make guessing hopeless."""
        if hmac.compare_digest(key.encode(), self._key):
            return None
        with self._lock:
            pending = self._pending.get(request_id)
            if pending is not None:
                pending["tries"] += 1
                if pending["tries"] >= TRIES_PER_SIGN_IN:
                    self._pending.pop(request_id, None)
                    return "Too many wrong keys for this sign-in. Start again from your AI app."
        return "That owner key is not right."

    def complete(self, request_id: str) -> Optional[str]:
        """After a right owner key: the URL that sends the app its authorization code."""
        now = self._now()
        with self._lock:
            pending = self._pending.pop(request_id, None)
            if not pending or pending["expires_at"] <= now:
                return None
            params: AuthorizationParams = pending["params"]
            if pending["client_id"] in self._state["clients"]:
                self._state["clients"][pending["client_id"]]["_signed_in"] = True
                self._save()
            code = secrets.token_urlsafe(32)
            self._codes = {k: c for k, c in self._codes.items() if c.expires_at > now}
            self._codes[code] = AuthorizationCode(
                code=code, scopes=params.scopes or [SCOPE], expires_at=now + CODE_TTL,
                client_id=pending["client_id"], code_challenge=params.code_challenge,
                redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=self.resource, subject="owner")
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    def pending_app(self, request_id: str) -> Optional[tuple]:
        """(name the app gave itself, the site sign-in sends the owner back to)."""
        p = self._pending.get(request_id)
        if not p or p["expires_at"] <= self._now():
            return None
        raw = self._state["clients"].get(p["client_id"], {})
        u = urlparse(str(p["params"].redirect_uri))
        return raw.get("client_name") or "An app", u.hostname or "?", f"{u.scheme}://{u.netloc}"


HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY",
           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
           "Referrer-Policy": "no-referrer"}


def _headers(redirect_origin: str) -> Dict[str, str]:
    """Browsers apply form-action to the redirect after the form, so the app's own origin is allowed too."""
    return {**HEADERS, "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
            f"form-action 'self' {redirect_origin}; frame-ancestors 'none'"}


def _page(app: tuple, request_id: str, message: str = "") -> HTMLResponse:
    e = html.escape
    name, site, origin = app
    note = f'<p style="color:#b00020">{e(message)}</p>' if message else ""
    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Sign in to Gohvio MCP</title>
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:system-ui,sans-serif;max-width:28rem;margin:4rem auto;padding:0 1rem">
<h1 style="font-size:1.4rem">Connect an app to your Gohvio MCP server</h1>
<p>The app calls itself <b>{e(name)}</b>, a name it chose. After you connect, you go back to
<b>{e(site)}</b>, and that site gets read access to everything this server reads.</p>
<p><b>Only continue if you started this yourself, from your AI app just now, and {e(site)} is that app's
site</b> (for example chatgpt.com or claude.ai). If someone sent you this link, close this page.</p>
<p>Enter the owner key you set as <code>GOHVIO_MCP_OWNER_KEY</code>. Gohvio MCP stays read-only: it never writes to
your CRM or files.</p>
{note}<form method="post" action="/login">
<input type="hidden" name="request" value="{e(request_id)}">
<label>Owner key<br><input type="password" name="key" autocomplete="current-password" required
 style="width:100%;padding:.5rem;margin:.5rem 0"></label>
<button type="submit" style="padding:.5rem 1rem">Connect</button></form></body></html>"""
    return HTMLResponse(body, headers=_headers(origin))


GONE = "This approval link was used or has expired. Ask for a new one in your AI app."
CHANGED = ("The guardrails changed after this link was made, so nothing can be approved or removed with it. "
           "Check them in your AI app and ask for a new link.")


def _approve_page(view: Dict[str, Any], token: str, public_url: str, message: str = "") -> HTMLResponse:
    """The owner's approval page: the exact rules, their fingerprint, the owner key and the approver's name."""
    from gohvio_rules.chat_guardrails import approved_how, describe
    e = html.escape
    removing = view["action"] == "remove"
    verb = "Remove" if removing else "Approve"
    host = urlparse(public_url).netloc

    def text(rule: Dict[str, Any]) -> str:  # the full rule in Gohvio's format: what the fingerprint covers
        return yaml.safe_dump(rule, sort_keys=False, allow_unicode=True, default_flow_style=False).strip()

    rows = "".join(
        f"<li style=\"margin:.6rem 0\">"
        + (f"<b>{e(str(x.get('from_text', '')))}</b><br><small>Read as: {e(describe(x.get('rule') or {}))}</small>"
           if x.get("from_text") else f"<b>{e(describe(x.get('rule') or {}))}</b>")
        + f"<br><code>{e(str(x.get('rule_id')))}</code>, severity: {e(str((x.get('rule') or {}).get('severity', 'error')))}"
        + (f"<br><small>Approved by {e(str(x.get('approved_by', '')))}, {e(approved_how(x))}</small>" if removing else "")
        + f"<pre style=\"white-space:pre-wrap;background:#f4f4f4;padding:.5rem;font-size:.85rem\">{e(text(x.get('rule') or {}))}</pre>"
        + "</li>" for x in view["entries"])
    what = ("These approved guardrails stop being applied once you remove them."
            if removing else "Gohvio MCP applies these guardrails to every check once you approve them.")
    note = f'<p style="color:#b00020">{e(message)}</p>' if message else ""
    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{verb} guardrails: Gohvio MCP</title>
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1rem">
<p style="font-size:1.1rem;border:2px solid #333;padding:.6rem">This page is on <b>{e(host)}</b><br>
<small>Only enter your owner key on a page at {e(public_url)}. If the address bar shows anything else, close this page.</small></p>
<h1 style="font-size:1.4rem">{verb} {len(view["entries"])} guardrail(s)</h1>
<p>Fingerprint <b style="font-size:1.5rem;font-family:monospace">{e(view["fingerprint"][:16])}</b><br>
<small>Check it matches the fingerprint your AI app showed you. Full fingerprint of exactly these rules:
<code style="word-break:break-all">{e(view["fingerprint"])}</code></small></p>
<p>Your AI app asked for this. <b>Only continue if you asked for it just now and these are the rules you mean.</b>
{e(what)}</p>
<ol style="padding-left:1.2rem">{rows}</ol>
<p><small>If any rule changes before you click {verb}, nothing is {verb.lower()}d.</small></p>
{note}<form method="post" action="/approve">
<input type="hidden" name="link" value="{e(token)}">
<input type="hidden" name="fingerprint" value="{e(view["fingerprint"])}">
<label>Your name (recorded as who {verb.lower()}d them)<br><input type="text" name="name" maxlength="80" required
 autocomplete="name" style="width:100%;padding:.5rem;margin:.5rem 0"></label>
<label>Owner key (<code>GOHVIO_MCP_OWNER_KEY</code>)<br><input type="password" name="key" autocomplete="current-password"
 required style="width:100%;padding:.5rem;margin:.5rem 0"></label>
<button type="submit" style="padding:.5rem 1rem">{verb}</button></form></body></html>"""
    return HTMLResponse(body, headers=HEADERS)


def _cross_site(request: Request, public_url: str) -> bool:
    """A state change must come from this server's own page: a browser sends Origin (and Sec-Fetch-Site) on a POST."""
    origin = request.headers.get("origin")
    if origin and origin != "null":
        p = urlparse(public_url)
        if origin.rstrip("/") != f"{p.scheme}://{p.netloc}":
            return True
    return request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")


def add_routes(mcp: Any, auth: OwnerAuth, engine: Any = None) -> None:
    @mcp.custom_route("/login", methods=["GET", "POST"])
    async def login(request: Request) -> Response:
        if request.method == "GET":
            request_id = request.query_params.get("request", "")
            app = auth.pending_app(request_id)
            if app is None:
                return PlainTextResponse("This sign-in was replaced or has expired. Start again from your AI app.",
                                         status_code=400, headers=HEADERS)
            return _page(app, request_id)
        form = await request.form()
        request_id, key = str(form.get("request", "")), str(form.get("key", ""))
        app = auth.pending_app(request_id)
        if app is None:
            return PlainTextResponse("This sign-in was replaced or has expired. Start again from your AI app.",
                                     status_code=400, headers=HEADERS)
        problem = auth.check_owner_key(request_id, key)
        if problem:
            await anyio.sleep(WRONG_KEY_DELAY)
            if auth.pending_app(request_id) is None:
                return PlainTextResponse(problem, status_code=400, headers=HEADERS)
            return _page(app, request_id, problem)
        target = auth.complete(request_id)
        if target is None:
            return PlainTextResponse("This sign-in was replaced or has expired. Start again from your AI app.",
                                     status_code=400, headers=HEADERS)
        return RedirectResponse(target, status_code=302, headers=_headers(app[2]))

    if engine is not None:
        add_approval_routes(mcp, auth, engine)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return PlainTextResponse("ok")


def add_approval_routes(mcp: Any, auth: OwnerAuth, engine: Any) -> None:
    """/approve: a person approves (or removes approved) chat guardrails with the owner key. GET only shows;
    every change is a POST carrying the one-time link token, the fingerprint shown and the owner key."""
    chat = engine.chat

    @mcp.custom_route("/approve", methods=["GET", "POST"])
    async def approve(request: Request) -> Response:
        if request.method == "GET":
            token = request.query_params.get("link", "")
            view = chat.open_link(token)
            if view is None:
                return PlainTextResponse(GONE, status_code=400, headers=HEADERS)
            if view["changed"]:
                return PlainTextResponse(CHANGED, status_code=409, headers=HEADERS)
            return _approve_page(view, token, auth.public_url)
        if _cross_site(request, auth.public_url):
            return PlainTextResponse("This form only works from this server's own page.", status_code=403, headers=HEADERS)
        form = await request.form()
        token, key = str(form.get("link", "")), str(form.get("key", ""))
        shown, name = str(form.get("fingerprint", "")), str(form.get("name", ""))
        view = chat.open_link(token)
        if view is None:
            return PlainTextResponse(GONE, status_code=400, headers=HEADERS)
        if not auth.is_owner_key(key):
            alive = chat.wrong_key(token)  # counted before any await: parallel guesses each use a try (Hulk P4)
            await anyio.sleep(WRONG_KEY_DELAY)
            if not alive:
                return PlainTextResponse("Too many wrong owner keys for this link. Ask for a new one in your AI app.",
                                         status_code=400, headers=HEADERS)
            return _approve_page(view, token, auth.public_url, "That owner key is not right.")
        result = await anyio.to_thread.run_sync(engine.owner_decision, token, shown, name)
        if result.error is not None:
            still = chat.open_link(token)
            if still is not None and not still["changed"]:  # nothing was used up (for example, no name): try again
                return _approve_page(still, token, auth.public_url, f"{result.error.message} {result.error.next_step}".strip())
            return PlainTextResponse(f"{result.error.message} {result.error.next_step}".strip(),
                                     status_code=409, headers=HEADERS)
        e = html.escape
        body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Done: Gohvio MCP</title></head>
<body style="font-family:system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1rem">
<h1 style="font-size:1.4rem">Done</h1><p>{e(result.summary)}</p>
<p><small>Fingerprint <code style="word-break:break-all">{e(str(result.data.get("fingerprint", "")))}</code>. Audit id
<code>{e(str(result.audit_id))}</code>. </small></p>
<p>Tell your AI app it's done; its next check {"no longer uses" if "removed" in result.data else "uses"} them.</p></body></html>"""
        return HTMLResponse(body, headers=HEADERS)


def settings(public_url: str) -> AuthSettings:
    url = public_url.rstrip("/")
    return AuthSettings(issuer_url=url, resource_server_url=url + "/mcp", validate_token_resource=True,
                        required_scopes=[SCOPE],
                        client_registration_options=ClientRegistrationOptions(
                            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
                        revocation_options=RevocationOptions(enabled=True))


def public_url_from_env(env: Dict[str, str], port: int) -> str:
    url = setting("PUBLIC_URL", env) or (f"https://{env['RAILWAY_PUBLIC_DOMAIN']}"
                                          if env.get("RAILWAY_PUBLIC_DOMAIN") else "")
    if not url:
        return f"http://localhost:{port}"
    p = urlparse(url)
    if p.scheme != "https" and p.hostname not in ("localhost", "127.0.0.1"):
        raise OnlineConfigError("GOHVIO_MCP_PUBLIC_URL must start with https:// (apps send your sign-in to it).")
    return url.rstrip("/")
