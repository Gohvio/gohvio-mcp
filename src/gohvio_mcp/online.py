"""Online mode: one business runs its own Lumi on a server it controls (Emily, 14 Dec 2026, option A).

The server is for one owner. Any MCP app (ChatGPT, Claude, ...) connects with OAuth: the app
registers itself, the owner signs in once on /login with the owner key (LUMI_OWNER_KEY), and
the app gets a token. Without the owner key nobody gets a token, so nobody can call a tool.

Nothing here sends data anywhere: tokens live in this server's state folder, stored only as
hashes, and the business's data stays on its own server and CRM.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
                                      RefreshToken, RegistrationError, TokenError, construct_redirect_uri)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

SCOPE = "lumi"
MIN_KEY_LENGTH = 20
ACCESS_TTL = 3600                 # 1 hour
REFRESH_TTL = 30 * 24 * 3600      # 30 days
CODE_TTL = 300                    # 5 minutes
PENDING_TTL = 600                 # the owner has 10 minutes to sign in
MAX_CLIENTS = 50                  # registration is open by design (apps register themselves): cap it
MAX_PENDING = 100
LOCK_AFTER = 5                    # wrong owner keys in a row before sign-in is locked
LOCK_SECONDS = 900


class OnlineConfigError(Exception):
    pass


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _safe_redirect(uri: str) -> bool:
    """Apps must send the owner back over HTTPS, or to this computer (local apps)."""
    p = urlparse(uri)
    return p.scheme == "https" or (p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1", "::1"))


class OwnerAuth:
    """OAuth authorization server for a single owner. Implements the MCP SDK's
    OAuthAuthorizationServerProvider. State (registered apps, hashed tokens) is saved to
    `state_dir/oauth.json`, so a restart does not disconnect the apps."""

    def __init__(self, owner_key: str, public_url: str, state_dir: Path, now=time.time):
        if len(owner_key) < MIN_KEY_LENGTH:
            raise OnlineConfigError(f"LUMI_OWNER_KEY must be at least {MIN_KEY_LENGTH} characters. "
                                    "Generate one with: python3 -c \"import secrets; print(secrets.token_urlsafe(32))\"")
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
        self._failures = 0
        self._locked_until = 0.0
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
            data.update(owner=fingerprint, access={}, refresh={})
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
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in client_info.redirect_uris or []]
        if not uris or not all(_safe_redirect(u) for u in uris):
            raise RegistrationError(error="invalid_redirect_uri",
                                    error_description="redirect_uris must be https (or localhost)")
        with self._lock:
            if len(self._state["clients"]) >= MAX_CLIENTS:
                raise RegistrationError(error="invalid_client_metadata",
                                        error_description="too many registered apps; restart with a new owner key")
            self._state["clients"][client_info.client_id] = client_info.model_dump(mode="json", exclude_none=True)
            self._save()

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") != self.resource:
            raise AuthorizeError(error="invalid_request", error_description="unknown resource")
        now = self._now()
        with self._lock:
            self._pending = {k: v for k, v in self._pending.items() if v["expires_at"] > now}
            if len(self._pending) >= MAX_PENDING:
                raise AuthorizeError(error="temporarily_unavailable", error_description="too many sign-ins waiting")
            request_id = secrets.token_urlsafe(32)
            self._pending[request_id] = {"client_id": client.client_id, "params": params,
                                         "expires_at": now + PENDING_TTL}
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
    def check_owner_key(self, key: str) -> Optional[str]:
        """None if the key is right; otherwise why sign-in failed. Locks after LOCK_AFTER wrong keys."""
        now = self._now()
        with self._lock:
            if now < self._locked_until:
                return "Too many wrong keys. Sign-in is locked for 15 minutes."
            if hmac.compare_digest(key.encode(), self._key):
                self._failures = 0
                return None
            self._failures += 1
            if self._failures >= LOCK_AFTER:
                self._failures, self._locked_until = 0, now + LOCK_SECONDS
                return "Too many wrong keys. Sign-in is locked for 15 minutes."
            return "That owner key is not right."

    def complete(self, request_id: str) -> Optional[str]:
        """After a right owner key: the URL that sends the app its authorization code."""
        now = self._now()
        with self._lock:
            pending = self._pending.pop(request_id, None)
            if not pending or pending["expires_at"] <= now:
                return None
            params: AuthorizationParams = pending["params"]
            code = secrets.token_urlsafe(32)
            self._codes = {k: c for k, c in self._codes.items() if c.expires_at > now}
            self._codes[code] = AuthorizationCode(
                code=code, scopes=params.scopes or [SCOPE], expires_at=now + CODE_TTL,
                client_id=pending["client_id"], code_challenge=params.code_challenge,
                redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=self.resource, subject="owner")
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    def pending_app(self, request_id: str) -> Optional[str]:
        p = self._pending.get(request_id)
        if not p or p["expires_at"] <= self._now():
            return None
        raw = self._state["clients"].get(p["client_id"], {})
        return raw.get("client_name") or "An app"


HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY",
           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
           "Referrer-Policy": "no-referrer"}


def _page(app: str, request_id: str, message: str = "") -> HTMLResponse:
    e = html.escape
    note = f'<p style="color:#b00020">{e(message)}</p>' if message else ""
    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Sign in to Lumi</title>
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:system-ui,sans-serif;max-width:28rem;margin:4rem auto;padding:0 1rem">
<h1 style="font-size:1.4rem">Connect {e(app)} to your Lumi</h1>
<p>Only the owner of this Lumi server can connect an app. Enter the owner key you set as
<code>LUMI_OWNER_KEY</code>. Lumi stays read-only: it never writes to your CRM or files.</p>
{note}<form method="post" action="/login">
<input type="hidden" name="request" value="{e(request_id)}">
<label>Owner key<br><input type="password" name="key" autocomplete="current-password" required
 style="width:100%;padding:.5rem;margin:.5rem 0"></label>
<button type="submit" style="padding:.5rem 1rem">Connect</button></form></body></html>"""
    return HTMLResponse(body, headers=HEADERS)


def add_routes(mcp: Any, auth: OwnerAuth) -> None:
    @mcp.custom_route("/login", methods=["GET", "POST"])
    async def login(request: Request) -> Response:
        if request.method == "GET":
            request_id = request.query_params.get("request", "")
            app = auth.pending_app(request_id)
            if app is None:
                return PlainTextResponse("This sign-in link has expired. Start again from your AI app.",
                                         status_code=400, headers=HEADERS)
            return _page(app, request_id)
        form = await request.form()
        request_id, key = str(form.get("request", "")), str(form.get("key", ""))
        app = auth.pending_app(request_id)
        if app is None:
            return PlainTextResponse("This sign-in link has expired. Start again from your AI app.",
                                     status_code=400, headers=HEADERS)
        problem = auth.check_owner_key(key)
        if problem:
            return _page(app, request_id, problem)
        target = auth.complete(request_id)
        if target is None:
            return PlainTextResponse("This sign-in link has expired. Start again from your AI app.",
                                     status_code=400, headers=HEADERS)
        return RedirectResponse(target, status_code=302, headers=HEADERS)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return PlainTextResponse("ok")


def settings(public_url: str) -> AuthSettings:
    url = public_url.rstrip("/")
    return AuthSettings(issuer_url=url, resource_server_url=url + "/mcp", validate_token_resource=True,
                        required_scopes=[SCOPE],
                        client_registration_options=ClientRegistrationOptions(
                            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
                        revocation_options=RevocationOptions(enabled=True))


def public_url_from_env(env: Dict[str, str], port: int) -> str:
    url = env.get("LUMI_PUBLIC_URL") or (f"https://{env['RAILWAY_PUBLIC_DOMAIN']}"
                                          if env.get("RAILWAY_PUBLIC_DOMAIN") else "")
    if not url:
        return f"http://localhost:{port}"
    p = urlparse(url)
    if p.scheme != "https" and p.hostname not in ("localhost", "127.0.0.1"):
        raise OnlineConfigError("LUMI_PUBLIC_URL must start with https:// (apps send your sign-in to it).")
    return url.rstrip("/")
