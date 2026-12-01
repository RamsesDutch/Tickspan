"""Optional, process-local credentials for official Sign in with ChatGPT."""

from base64 import urlsafe_b64encode
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
import sqlite3
from threading import Lock
from time import monotonic, sleep
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from .shadow_identity import verify_identity_token


ISSUER = "https://auth.openai.com"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
DISCOVERY = ISSUER + "/.well-known/openid-configuration"
JWKS = ISSUER + "/.well-known/jwks.json"
REVOKE = ISSUER + "/api/accounts/oauth/revoke"
RESOURCE = "https://api.openai.com/v1"
CALLBACK_PATH = "/oauth/chatgpt/callback"
NEW_CLIENT = "dynamic_agent_client"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
MAX_RESPONSE = 256 * 1024
TERMINAL_REFRESH_ERRORS = frozenset({
    "invalid_client", "invalid_grant", "invalid_refresh_token", "token_expired",
    "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused",
})


class ChatGPTAuthError(ValueError):
    """A sign-in error safe to display without echoing a provider response."""


class _AuthHTTPError(ChatGPTAuthError):
    def __init__(self, status: int = 0, code: str | None = None):
        super().__init__("The OpenAI sign-in service could not be reached. Try again." if not status
                         else f"The OpenAI sign-in request failed (HTTP {status}). Try again.")
        self.status = status
        self.code = code


def _request(url: str, fields: dict[str, str] | None = None) -> dict:
    """Use only the published identity origin and never forward OAuth secrets."""
    if url not in {TOKEN, DISCOVERY, JWKS, REVOKE}:
        raise ChatGPTAuthError("The OpenAI sign-in endpoint is invalid.")
    connection = HTTPSConnection("auth.openai.com", timeout=8)
    headers = {"Accept": "application/json"}
    body = None
    if fields is not None:
        body = urlencode(fields).encode("ascii")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        connection.request("GET" if fields is None else "POST", urlsplit(url).path, body, headers)
        with connection.getresponse() as reply:
            raw = reply.read(MAX_RESPONSE + 1)
            try:
                result = json.loads(raw) if raw and len(raw) <= MAX_RESPONSE else None
            except (ValueError, UnicodeError, RecursionError):
                result = None
            if reply.status != 200:
                code = result.get("error") if isinstance(result, dict) else None
                raise _AuthHTTPError(reply.status, code if isinstance(code, str) else None)
            if not raw and url == REVOKE:
                return {}
            if not isinstance(result, dict):
                raise ChatGPTAuthError("The OpenAI sign-in service returned an invalid response.")
            return result
    except (OSError, HTTPException):
        raise _AuthHTTPError() from None
    finally:
        connection.close()


def _valid_issued_client(value: str | None) -> bool:
    return isinstance(value, str) and value != NEW_CLIENT and bool(re.fullmatch(r"[A-Za-z0-9._~-]{1,256}", value))


def _opaque(value: str | None, limit: int = 65_536) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and value.isascii() and value.isprintable() \
        and not any(char.isspace() for char in value)


def _same(first: str, second: str) -> bool:
    return compare_digest(first.encode("utf-8"), second.encode("utf-8"))


def _validate_redirect(value: str) -> None:
    port = (re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})" + CALLBACK_PATH, value)
            if isinstance(value, str) else None)
    if port is None or int(port[1]) > 65535:
        raise ChatGPTAuthError("ChatGPT sign-in requires the local Tickspan address at 127.0.0.1.")


@dataclass(frozen=True, slots=True)
class _Registration:
    client_id: str = field(repr=False)
    subject: str = field(repr=False)
    name: str
    email: str

    @property
    def key(self) -> str:
        return sha256(f"{self.client_id}\0{self.subject}".encode("utf-8")).hexdigest()[:32]

    def public(self) -> dict:
        return {
            "registration": self.key,
            "name": self.name,
            "email": self.email,
            "label": f"{self.email or self.name or 'ChatGPT account'} ({self.key[:6]})",
        }


class _Registrations:
    """Persist stable, non-secret registration metadata and the host ID only."""

    def __init__(self, path: Path | None):
        self._path = path
        self._host = uuid4().urn
        self._known: dict[str, _Registration] = {}

    def _open(self) -> sqlite3.Connection:
        path = self._path
        if path is None:
            raise ValueError("No registration path.")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise OSError("Invalid local registration path.")
        fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        return sqlite3.connect(path, timeout=3)

    def _prepare(self, db: sqlite3.Connection) -> None:
        db.execute("CREATE TABLE IF NOT EXISTS host (id INTEGER PRIMARY KEY CHECK(id=1), uuid TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS registrations (
            client_id TEXT PRIMARY KEY, subject TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO host (id, uuid) VALUES (1, ?)", (self._host,))
        self._host = db.execute("SELECT uuid FROM host WHERE id=1").fetchone()[0]

    def load(self, *, create: bool = False) -> None:
        if self._path is None or (not create and not self._path.exists()):
            return
        try:
            with closing(self._open()) as db, db:
                self._prepare(db)
                rows = db.execute("SELECT client_id, subject, name, email FROM registrations")
                self._known = {record.key: record for record in (_Registration(*row) for row in rows)}
        except (OSError, sqlite3.Error, TypeError, ValueError):
            raise ChatGPTAuthError("Tickspan could not read its local ChatGPT registrations.") from None

    def host(self) -> str:
        self.load(create=True)
        return self._host

    def get(self, key: str) -> _Registration | None:
        return self._known.get(key)

    def public(self) -> list[dict]:
        return [record.public() for record in self._known.values()]

    def put(self, record: _Registration) -> None:
        if self._path is not None:
            try:
                with closing(self._open()) as db, db:
                    self._prepare(db)
                    stored = db.execute("SELECT subject FROM registrations WHERE client_id=?",
                                        (record.client_id,)).fetchone()
                    if stored is not None and stored[0] != record.subject:
                        raise ChatGPTAuthError("This ChatGPT sign-in does not match the saved account.")
                    db.execute("""INSERT INTO registrations (client_id, subject, name, email)
                        VALUES (?, ?, ?, ?) ON CONFLICT(client_id) DO UPDATE SET
                        name=excluded.name, email=excluded.email""",
                        (record.client_id, record.subject, record.name, record.email))
            except (OSError, sqlite3.Error):
                raise ChatGPTAuthError("Tickspan could not save its local ChatGPT registration.") from None
        if any(old.client_id == record.client_id and old.subject != record.subject
               for old in self._known.values()):
            raise ChatGPTAuthError("This ChatGPT sign-in does not match the saved account.")
        self._known[record.key] = record


@dataclass(slots=True, repr=False)
class _Attempt:
    state: str
    nonce: str
    verifier: str
    redirect_uri: str
    expires_at: float
    registration: _Registration | None
    client_id: str
    exchanging: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class _Session:
    registration: _Registration
    access_token: str
    refresh_token: str | None
    scopes: frozenset[str]
    expires_at: float

    @property
    def plan_allowed(self) -> bool:
        return PLAN_SCOPE in self.scopes and "resource.invoke" in self.scopes


def _session(data: dict, registration: _Registration, *, previous: _Session | None = None) -> _Session:
    access = data.get("access_token")
    renewable = data.get("refresh_token")
    scope = data.get("scope", " ".join(previous.scopes) if previous else "")
    expiry = data.get("expires_in")
    if (not _opaque(access) or not isinstance(data.get("token_type"), str)
            or data["token_type"].lower() != "bearer" or type(expiry) is not int or not 0 < expiry <= 86_400
            or (renewable is not None and not _opaque(renewable)) or (previous and not renewable)
            or not isinstance(scope, str) or len(scope) > 4096):
        raise ChatGPTAuthError("OpenAI returned an invalid sign-in session. Sign in again.")
    return _Session(registration, access, renewable, frozenset(scope.split()), monotonic() + expiry)


class ChatGPTAuth:
    """Manage opt-in ChatGPT plan credentials wholly on the local server."""

    def __init__(self, registration_path: Path | None = None, *,
                 transport: Callable[[str, dict[str, str] | None], dict] | None = None):
        self._registrations = _Registrations(registration_path)
        self._request = transport or _request
        self._lock = Lock()
        self._refresh_lock = Lock()
        self._attempt: _Attempt | None = None
        self._active: _Session | None = None
        self._retry_client: tuple[str, float] | None = None
        self._message = ""
        self._status = "disconnected"
        self._loaded = False

    def _load(self) -> None:
        if not self._loaded:
            self._registrations.load()
            self._loaded = True

    def _expire_attempt(self) -> None:
        if self._attempt is not None and not self._attempt.exchanging and monotonic() >= self._attempt.expires_at:
            self._attempt = None
            self._status = "expired"
            self._message = "ChatGPT sign-in timed out. Continue with ChatGPT to try again."

    def status(self) -> dict:
        with self._lock:
            try:
                self._load()
            except ChatGPTAuthError as exc:
                self._status = "error"
                self._message = str(exc)
            self._expire_attempt()
            status = self._status
            if self._attempt is not None:
                status = "pending"
            elif self._active is not None:
                if not self._active.plan_allowed:
                    status = "consent_required"
                elif self._active.expires_at <= monotonic() and not self._active.refresh_token:
                    status = "expired"
                else:
                    status = "connected"
            return {
                "available": True,
                "status": status,
                "identity": self._active.registration.public() if self._active else None,
                "registrations": self._registrations.public(),
                "message": self._message,
            }

    def start(self, redirect_uri: str, registration: str | None = None) -> str:
        _validate_redirect(redirect_uri)
        if registration is not None and not isinstance(registration, str):
            raise ChatGPTAuthError("Choose a saved ChatGPT account or start a new sign-in.")
        with self._lock:
            host = self._registrations.host()
            self._loaded = True
            known = self._registrations.get(registration) if registration is not None else None
            if registration is not None and known is None:
                raise ChatGPTAuthError("This ChatGPT registration was not found.")
            retry = self._retry_client
            client = NEW_CLIENT
            if known is not None:
                client = known.client_id
            elif retry is not None and monotonic() < retry[1]:
                client = retry[0]
            self._retry_client = None
            attempt = _Attempt(token_urlsafe(32), token_urlsafe(32), token_urlsafe(64),
                               redirect_uri, monotonic() + 600, known, client)
            self._attempt = attempt
            self._status = "pending"
            self._message = "Continue in the ChatGPT sign-in window."
            params = {
                "client_id": client,
                "ext_agent_host_id": host,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": SCOPES,
                "resource": RESOURCE,
                "state": attempt.state,
                "nonce": attempt.nonce,
                "code_challenge_method": "S256",
                "code_challenge": urlsafe_b64encode(sha256(attempt.verifier.encode("ascii")).digest())
                                  .decode("ascii").rstrip("="),
            }
            if client == NEW_CLIENT:
                params["agent_name_hint"] = "Tickspan"
            elif known:
                if known.email:
                    params["login_hint"] = known.email
                if self._active and self._active.registration.key == known.key and not self._active.plan_allowed:
                    params["prompt"] = "consent"
            return AUTHORIZE + "?" + urlencode(params)

    def _verify_identity(self, data: dict, client: str, nonce: str) -> _Registration:
        identity = data.get("id_token")
        access_token = data.get("access_token")
        if not _opaque(identity) or not _opaque(access_token):
            raise ChatGPTAuthError("OpenAI did not return a verifiable ChatGPT identity.")
        try:
            keys = self._request(JWKS, None).get("keys")
            claims = verify_identity_token(identity, keys, issuer=ISSUER, audience=client, nonce=nonce,
                                           access_token=access_token)
        except ChatGPTAuthError:
            raise
        except (AttributeError, ValueError):
            raise ChatGPTAuthError("OpenAI returned a ChatGPT identity that Tickspan could not verify.") from None
        name, email = claims.get("name"), claims.get("email")
        return _Registration(client, claims["sub"], name.strip()[:120] if isinstance(name, str) else "",
                             email.strip()[:254] if isinstance(email, str) and claims.get("email_verified") is True else "")

    def _return_fields(self, query: str) -> dict[str, str]:
        try:
            if not isinstance(query, str) or len(query) > 16_384:
                raise ValueError
            fields = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=12)
            if any(len(items) != 1 for items in fields.values()):
                raise ValueError
        except ValueError:
            with self._lock:
                message = "ChatGPT returned an invalid sign-in callback. Start sign-in again from Shadow."
                self._message = message
                self._status = "error"
            raise ChatGPTAuthError(message) from None
        return {name: items[0] for name, items in fields.items()}

    def finish(self, query: str) -> None:
        returned = self._return_fields(query)
        with self._lock:
            self._expire_attempt()
            attempt = self._attempt
            if (attempt is None or attempt.exchanging or not _opaque(returned.get("state"), 128)
                    or not _same(attempt.state, returned["state"])):
                if self._status != "expired" and (self._active is None or attempt is not None):
                    self._message = "The sign-in window no longer matches this Tickspan session. Start sign-in again from Shadow."
                    if attempt is None:
                        self._status = "error"
                raise ChatGPTAuthError("This ChatGPT sign-in attempt is no longer valid.")
            attempt.exchanging = True
        retry_client = None
        try:
            if "error" in returned:
                if returned["error"] == "access_denied":
                    raise ChatGPTAuthError("ChatGPT sign-in or plan permission was declined. Continue with ChatGPT to retry.")
                if returned["error"] == "temporarily_unavailable":
                    raise ChatGPTAuthError("ChatGPT sign-in is temporarily unavailable. Try again later.")
                raise ChatGPTAuthError("OpenAI declined this ChatGPT sign-in. Check your account and workspace and try again.")
            client = returned.get("client_id")
            if attempt.client_id != NEW_CLIENT:
                if client is not None and client != attempt.client_id:
                    raise ChatGPTAuthError("The callback does not match the selected ChatGPT account.")
                client = attempt.client_id
            if not _valid_issued_client(client) or not _opaque(returned.get("code"), 8192) \
                    or returned.get("iss", ISSUER) != ISSUER:
                raise ChatGPTAuthError("OpenAI did not complete the ChatGPT registration.")
            try:
                token = self._request(TOKEN, {
                    "grant_type": "authorization_code",
                    "code": returned["code"],
                    "client_id": client,
                    "code_verifier": attempt.verifier,
                    "redirect_uri": attempt.redirect_uri,
                    "resource": RESOURCE,
                })
            except _AuthHTTPError as exc:
                if exc.code == "invalid_grant":
                    # Reuse the issued client without trusting or persisting an
                    # account until a fresh, verified authorization completes.
                    if attempt.registration is None:
                        retry_client = client
                    raise ChatGPTAuthError("OpenAI could not use this sign-in code. Continue with ChatGPT to get a fresh code.") from None
                if exc.status in (401, 403):
                    raise ChatGPTAuthError("OpenAI declined the sign-in exchange. Check your ChatGPT account and workspace permissions.") from None
                raise
            record = self._verify_identity(token, client, attempt.nonce)
            if attempt.registration is not None and attempt.registration.subject != record.subject:
                raise ChatGPTAuthError("This ChatGPT sign-in does not match the saved account.")
            active = _session(token, record)
            with self._lock:
                if self._attempt is not attempt:
                    raise ChatGPTAuthError("This ChatGPT sign-in attempt is no longer valid.")
                self._registrations.put(record)
                self._active = active
                self._attempt = None
                self._status = "connected" if active.plan_allowed else "consent_required"
                self._message = "" if active.plan_allowed else "Enable ChatGPT plan usage to run AI reviews."
        except ChatGPTAuthError as exc:
            with self._lock:
                if self._attempt is attempt:
                    self._attempt = None
                    if retry_client is not None:
                        self._retry_client = retry_client, monotonic() + 600
                    self._status = "consent_required" if returned.get("error") == "access_denied" else "error"
                    self._message = str(exc)
            raise

    def access_token(self) -> str:
        with self._refresh_lock:
            with self._lock:
                session = self._active
                if session is None or not session.plan_allowed:
                    raise ChatGPTAuthError("Connect a ChatGPT account and allow plan usage to run AI reviews.")
                if session.expires_at > monotonic() + (30 if session.refresh_token else 0):
                    return session.access_token
                if not session.refresh_token:
                    self._active = None
                    self._status = "expired"
                    self._message = "Your ChatGPT session expired. Sign in again."
                    raise ChatGPTAuthError(self._message)
            try:
                response = self._request(TOKEN, {
                    "grant_type": "refresh_token",
                    "client_id": session.registration.client_id,
                    "refresh_token": session.refresh_token,
                    "resource": RESOURCE,
                })
                renewed = _session(response, session.registration, previous=session)
            except _AuthHTTPError as exc:
                with self._lock:
                    if self._active is session:
                        if exc.code in TERMINAL_REFRESH_ERRORS:
                            self._active = None
                            self._status = "expired"
                            self._message = "Your ChatGPT session ended. Sign in again."
                            raise ChatGPTAuthError(self._message) from None
                        if session.expires_at > monotonic():
                            return session.access_token
                raise
            with self._lock:
                if self._active is not session:
                    raise ChatGPTAuthError("The ChatGPT account changed. Try again.")
                self._active = renewed
                if not renewed.plan_allowed:
                    self._message = "Enable ChatGPT plan usage to run AI reviews."
                    raise ChatGPTAuthError(self._message)
                return renewed.access_token

    def disconnect(self) -> dict:
        with self._refresh_lock:
            with self._lock:
                former = self._active
                self._active = self._attempt = None
                self._retry_client = None
                self._status = "disconnected"
                self._message = ""
            if former is not None and former.refresh_token:
                try:
                    self._revoke(former)
                except ChatGPTAuthError:
                    with self._lock:
                        if self._active is None and self._attempt is None:
                            self._message = ("Signed out on this device. Open ChatGPT Settings to confirm "
                                             "remote disconnection.")
        return self.status()

    def _revoke(self, session: _Session) -> None:
        for attempt in range(2):
            try:
                endpoint = self._request(DISCOVERY, None).get("revocation_endpoint")
                if endpoint != REVOKE:
                    raise ChatGPTAuthError("OpenAI did not publish a valid sign-out endpoint.")
                self._request(endpoint, {
                    "token": session.refresh_token,
                    "token_type_hint": "refresh_token",
                    "client_id": session.registration.client_id,
                })
                return
            except _AuthHTTPError as exc:
                if attempt == 1 or 400 <= exc.status < 500:
                    raise
                sleep(.15)
