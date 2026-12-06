"""Endpoint auth (#24): a minimal OAuth 2.1 authorization server plus an optional static
bearer token, both checked by the MCP SDK's bearer middleware on /mcp.

OAuth: one pre-registered client (shared by Claude and ChatGPT), PKCE S256 (enforced by the SDK),
a consent page where the person signs in with their name and password (#145), and refresh-token
rotation with a grace period, so a retried refresh doesn't disconnect the connector.
Users (#46): the name and password typed on the consent page say whose log the connector gets
(chomp/users.py); every token carries that user as its subject. The static bearer token is
the owner's.
Issued tokens are stored hashed in SQLite (migration 0003) so a restart doesn't sign connectors
out. Authorization codes and pending consent pages live in memory; they last minutes.

With PUBLIC_URL unset Chomp runs in local-only mode: no auth, loopback bind only.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import logging
import secrets
import time
from contextlib import closing
from ipaddress import ip_address
from urllib.parse import urlencode, urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from chomp import db, users
from chomp.config import Settings

log = logging.getLogger("chomp.auth")

SCOPE = "chomp"
ACCESS_TTL_S = 86400
REFRESH_TTL_S = 365 * 86400  # each refresh starts it again: only a year unused signs out
# A refresh token that has been swapped for a new one keeps working this long, so a refresh
# whose answer got lost (and is retried with the old token) doesn't disconnect (#145).
REFRESH_GRACE_S = 86400
CODE_TTL_S = 300
CONSENT_TTL_S = 600
MAX_PENDING = 20
# Sign-in lockout: after this many wrong passwords for one name within the window, refuse
# that name until the window passes. Other people can still sign in (#145).
MAX_FAILURES = 5
LOCKOUT_S = 900
UNKNOWN_NAME = ""  # the lockout key every name that isn't a user shares
MIN_OWNER_PASSWORD_LEN = 12
MIN_SECRET_LEN = 32
CONNECTOR_CALLBACKS = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    "https://chatgpt.com/connector/oauth/e3AEiu3ZZRkR",
)
STATIC_CLIENT = "static-bearer"


class AuthConfigError(ValueError):
    pass


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def check_settings(settings: Settings) -> bool:
    """Validate the auth settings. Returns True when auth is on (PUBLIC_URL set).

    Refuses to start an unauthenticated server on anything but loopback, and refuses weak
    or missing secrets once Chomp is public."""
    if not settings.public_url:
        if not is_loopback(settings.host):
            raise AuthConfigError(
                f"HOST={settings.host} is reachable from other machines, so auth is required: "
                "set PUBLIC_URL, AUTH_PASSWORD, OAUTH_CLIENT_ID and OAUTH_CLIENT_SECRET"
            )
        return False
    url = urlsplit(settings.public_url)
    if url.scheme != "https" or not url.hostname or url.path not in ("", "/"):
        raise AuthConfigError("PUBLIC_URL must be https://<hostname> with no path")
    problems = []
    if len(settings.auth_password) < MIN_OWNER_PASSWORD_LEN:
        problems.append(f"AUTH_PASSWORD must be at least {MIN_OWNER_PASSWORD_LEN} characters")
    if not settings.oauth_client_id:
        problems.append("OAUTH_CLIENT_ID is required")
    if len(settings.oauth_client_secret) < MIN_SECRET_LEN:
        problems.append(f"OAUTH_CLIENT_SECRET must be at least {MIN_SECRET_LEN} characters")
    if settings.bearer_token and len(settings.bearer_token) < MIN_SECRET_LEN:
        problems.append(f"BEARER_TOKEN must be blank or at least {MIN_SECRET_LEN} characters")
    if problems:
        raise AuthConfigError("; ".join(problems))
    return True


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def subject(user_id: int) -> str:
    return str(user_id)


def user_id_of(subject: str | None) -> int | None:
    """The user a token's subject names."""
    try:
        return int(subject) if subject else None
    except ValueError:
        return None


class ChompAuthProvider:
    """OAuth authorization server for Chomp's users, backed by its SQLite database."""

    def __init__(self, settings: Settings):
        self.db_path = settings.db_path
        self.password = settings.auth_password
        self.bearer = settings.bearer_token
        self.client = OAuthClientInformationFull(
            client_id=settings.oauth_client_id,
            client_secret=settings.oauth_client_secret,
            redirect_uris=list(CONNECTOR_CALLBACKS),
            token_endpoint_auth_method="client_secret_post",
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            scope=SCOPE,
            client_name="Chomp connector",
        )
        self.consent_base = f"{settings.public_url}/consent"
        self.pending: dict[str, tuple[float, AuthorizationParams]] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.failures: dict[str, list[float]] = {}

    def _connect(self):
        return closing(db.connect(self.db_path))

    # --- clients (one, pre-registered; dynamic registration is off) ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if hmac.compare_digest(client_id, self.client.client_id):
            return self.client
        return None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        raise NotImplementedError("dynamic client registration is disabled")

    # --- authorization: hand off to the consent page ---

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        now = time.time()
        self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
        if len(self.pending) >= MAX_PENDING:  # drop the oldest rather than grow without bound
            del self.pending[min(self.pending, key=lambda k: self.pending[k][0])]
        session = secrets.token_urlsafe(24)
        self.pending[session] = (now + CONSENT_TTL_S, params)
        return f"{self.consent_base}?{urlencode({'session': session})}"

    def pending_params(self, session: str) -> AuthorizationParams | None:
        item = self.pending.get(session)
        if item is None or item[0] < time.time():
            return None
        return item[1]

    def _lock_key(self, name: str) -> str:
        """The lockout counter a name counts against: a real user's own, or one shared by every
        name that isn't a user, so made-up names can't crowd real users' lockouts out."""
        key = " ".join(name.split()).casefold()
        with self._connect() as conn:
            known = conn.execute("SELECT 1 FROM users WHERE name = ?", (key,)).fetchone()
        return key if known else UNKNOWN_NAME

    def locked_out(self, name: str) -> bool:
        """Whether this name has had too many wrong passwords lately."""
        cutoff = time.time() - LOCKOUT_S
        recent = {k: [t for t in times if t > cutoff] for k, times in self.failures.items()}
        self.failures = {k: times for k, times in recent.items() if times}
        return len(self.failures.get(self._lock_key(name), ())) >= MAX_FAILURES

    def check_password(self, name: str, password: str) -> int | None:
        """The id of the user with this name and password, or None (and a strike against the
        name towards lockout)."""
        with self._connect() as conn:
            user_id = users.authenticate(conn, name, password, self.password)
        if user_id is None:
            self.failures.setdefault(self._lock_key(name), []).append(time.time())
        return user_id

    def approve(self, session: str, user_id: int) -> str | None:
        """Issue the user a code for an approved consent session; returns the connector's
        redirect URL."""
        item = self.pending.pop(session, None)
        if item is None or item[0] < time.time():
            return None
        _, params = item
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or [SCOPE],
            expires_at=time.time() + CODE_TTL_S,
            client_id=self.client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject=subject(user_id),
        )
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        now = time.time()
        self.codes = {k: v for k, v in self.codes.items() if v.expires_at > now}
        code = self.codes.get(authorization_code)
        return code if code and code.client_id == client.client_id else None

    # --- tokens ---

    def _issue(
        self,
        client_id: str,
        user_id: int,
        scopes: list[str],
        resource: str | None,
        grant_id: str,
        used_refresh: str | None = None,
    ) -> OAuthToken:
        """New access and refresh tokens for a grant. The refresh token they replace (if any)
        keeps working for REFRESH_GRACE_S; older tokens just run out."""
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = int(time.time())
        rows = [
            (_hash(access), "access", grant_id, client_id, user_id, " ".join(scopes), resource,
             now + ACCESS_TTL_S),
            (_hash(refresh), "refresh", grant_id, client_id, user_id, " ".join(scopes), resource,
             now + REFRESH_TTL_S),
        ]  # fmt: skip
        with self._connect() as conn, db.transaction(conn):
            if used_refresh is not None:
                conn.execute(
                    "UPDATE oauth_tokens SET expires_at = min(expires_at, ?)"
                    " WHERE token_hash = ? AND kind = 'refresh'",
                    (now + REFRESH_GRACE_S, _hash(used_refresh)),
                )
            conn.execute("DELETE FROM oauth_tokens WHERE expires_at < ?", (now,))
            conn.executemany(
                "INSERT INTO oauth_tokens"
                " (token_hash, kind, grant_id, client_id, user_id, scopes, resource, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL_S,
            refresh_token=refresh,
            scope=" ".join(scopes),
        )

    def _load(self, token: str, kind: str):
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM oauth_tokens WHERE token_hash = ? AND kind = ? AND expires_at > ?",
                (_hash(token), kind, int(time.time())),
            ).fetchone()

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        self.codes.pop(authorization_code.code, None)
        user_id = user_id_of(authorization_code.subject)
        if user_id is None:
            raise ValueError("authorization code has no user")
        log.info("connector signed in for user %d", user_id)
        return self._issue(
            client.client_id,
            user_id,
            authorization_code.scopes,
            authorization_code.resource,
            secrets.token_urlsafe(16),
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        row = self._load(refresh_token, "refresh")
        if row is None or row["client_id"] != client.client_id:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=row["expires_at"],
            resource=row["resource"],
            subject=subject(row["user_id"]),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        row = self._load(refresh_token.token, "refresh")
        grant_id = row["grant_id"] if row else secrets.token_urlsafe(16)
        user_id = row["user_id"] if row else user_id_of(refresh_token.subject)
        if user_id is None:
            raise ValueError("refresh token has no user")
        # The old refresh token keeps working for a grace period (a retried refresh still
        # succeeds), then runs out.
        return self._issue(
            client.client_id,
            user_id,
            scopes or refresh_token.scopes,
            refresh_token.resource,
            grant_id,
            used_refresh=refresh_token.token,
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        if self.bearer and hmac.compare_digest(token.encode(), self.bearer.encode()):
            return AccessToken(
                token=token,
                client_id=STATIC_CLIENT,
                scopes=[SCOPE],
                subject=subject(users.OWNER_ID),
            )
        row = self._load(token, "access")
        if row is None:
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=row["expires_at"],
            resource=row["resource"],
            subject=subject(row["user_id"]),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        if token.client_id == STATIC_CLIENT:
            return  # the static bearer is revoked by changing BEARER_TOKEN
        with self._connect() as conn, db.transaction(conn):
            conn.execute(
                "DELETE FROM oauth_tokens WHERE grant_id IN"
                " (SELECT grant_id FROM oauth_tokens WHERE token_hash = ?)",
                (_hash(token.token),),
            )


CONSENT_PAGE = """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect to Chomp</title>
<body style="font-family:system-ui;max-width:28rem;margin:3rem auto;padding:0 1rem">
<h1>Connect to Chomp</h1>
<p>This connector is asking to read and write your meal log. Sign in with your Chomp name
and password, the ones you use on the dashboard.<br>
After you allow it, you'll return to <b>{redirect}</b>.</p>
{error}
<form method="post" action="/consent">
<input type="hidden" name="session" value="{session}">
<p><label>Name<br><input name="name" value="{name}" autofocus autocomplete="username"
 autocapitalize="none" style="width:100%;padding:.5rem"></label></p>
<p><label>Password<br><input type="password" name="password"
 autocomplete="current-password" style="width:100%;padding:.5rem"></label></p>
<button type="submit" style="padding:.5rem 1.5rem">Allow</button>
</form></body>"""
EXPIRED = "This sign-in expired or is unknown. Start again from your connector settings."
LOCKED = (
    "Too many wrong passwords for that name. Wait 15 minutes, then start again from your connector."
)
NO_STORE = {"Cache-Control": "no-store", "X-Frame-Options": "DENY"}


def add_consent_route(server: MCPServer, provider: ChompAuthProvider) -> None:
    def page(
        session: str, params: AuthorizationParams, error: str = "", name: str = ""
    ) -> HTMLResponse:
        return HTMLResponse(
            CONSENT_PAGE.format(
                redirect=html.escape(urlsplit(str(params.redirect_uri)).netloc),
                session=html.escape(session),
                name=html.escape(name),
                error=f'<p style="color:#b00">{html.escape(error)}</p>' if error else "",
            ),
            headers=NO_STORE,
        )

    @server.custom_route("/consent", methods=["GET", "POST"])
    async def consent(request: Request) -> Response:
        if request.method == "GET":
            session = request.query_params.get("session", "")
        else:
            form = await request.form()
            session = str(form.get("session", ""))
        params = provider.pending_params(session)
        if params is None:
            return HTMLResponse(EXPIRED, status_code=400, headers=NO_STORE)
        if request.method == "GET":
            return page(session, params)
        name = str(form.get("name", ""))[:100]
        if provider.locked_out(name):
            return HTMLResponse(LOCKED, status_code=429, headers=NO_STORE)
        user_id = provider.check_password(name, str(form.get("password", "")))
        if user_id is None:
            log.warning("consent: wrong name or password")
            if provider.locked_out(name):
                return HTMLResponse(LOCKED, status_code=429, headers=NO_STORE)
            return page(session, params, "Wrong name or password.", name)
        redirect = provider.approve(session, user_id)
        if redirect is None:
            return HTMLResponse(EXPIRED, status_code=400, headers=NO_STORE)
        return RedirectResponse(redirect, status_code=302, headers=NO_STORE)


def auth_settings(settings: Settings) -> AuthSettings:
    return AuthSettings(
        issuer_url=settings.public_url,
        resource_server_url=f"{settings.public_url}/mcp",
        # The provider stores each token's resource; the SDK compares it to /mcp.
        validate_token_resource=False,
        revocation_options=RevocationOptions(enabled=True),
        # Like the #23 spike Claude connected to: no scope is advertised or required. The
        # client may still ask for "chomp"; every token gets it.
        required_scopes=[],
    )


def transport_security(settings: Settings) -> TransportSecuritySettings | None:
    """Behind the tunnel the Host header is the public hostname. The SDK's DNS-rebinding
    check only allows localhost by default (421 otherwise), so name the public host."""
    if not settings.public_url:
        return None  # the SDK's loopback defaults apply
    host = urlsplit(settings.public_url).netloc
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[host, "127.0.0.1:*", "localhost:*"],
        allowed_origins=[
            f"https://{host}",
            "https://claude.ai",
            "https://claude.com",
            "http://localhost:*",
        ],
    )
