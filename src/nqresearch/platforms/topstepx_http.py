"""Keep a small pool of authenticated TLS connections to the TopstepX REST origin."""

from collections import deque
from collections.abc import Mapping
from contextlib import contextmanager
from http.client import HTTPException, HTTPSConnection, RemoteDisconnected
import json
import re
from select import select
from ssl import SSLEOFError, SSLContext, create_default_context
from threading import Lock, local
from time import monotonic
from typing import Any

from .base import TransportError


_HOST = "api.topstepx.com"
BASE_URL = f"https://{_HOST}"
_IDLE_SECONDS = 15
_MAX_IDLE = 4
_MAX_RESPONSE = 8 * 1024 * 1024
_READS = frozenset({
    "/api/Account/search", "/api/Contract/available", "/api/Contract/searchById",
    "/api/History/retrieveBars", "/api/Order/searchById", "/api/Order/v2/query",
    "/api/Position/searchOpen", "/api/Trade/search",
})
_CLOSED = (RemoteDisconnected, ConnectionError, SSLEOFError)


class _ConnectionPool:
    def __init__(self) -> None:
        self._lock = Lock()
        self._idle: deque[tuple[float, HTTPSConnection]] = deque()
        self._tls_context: SSLContext | None = None

    @staticmethod
    def _open(connection: HTTPSConnection) -> bool:
        sock = connection.sock
        if sock is None:
            return False
        try:
            # A quiet idle connection has no unread data. A pending EOF or
            # unsolicited bytes make it unsuitable for an order request.
            return not select((sock,), (), (), 0)[0]
        except (OSError, ValueError):
            return False

    @classmethod
    def _prepare(cls, connection: HTTPSConnection, timeout: float) -> bool:
        if not cls._open(connection):
            return False
        try:
            connection.sock.settimeout(timeout)
        except OSError:
            return False
        connection.timeout = timeout
        return True

    def borrow(self, timeout: float, *, fresh: bool = False) -> tuple[HTTPSConnection, bool]:
        with self._lock:
            if not fresh:
                deadline = monotonic() - _IDLE_SECONDS
                while self._idle and self._idle[0][0] <= deadline:
                    self._idle.popleft()[1].close()
                while self._idle:
                    _, connection = self._idle.pop()
                    if self._prepare(connection, timeout):
                        return connection, True
                    connection.close()
            if self._tls_context is None:
                # Restore http.client's HTTPS defaults with a shared trust store.
                context = create_default_context()
                context.set_alpn_protocols(["http/1.1"])
                if context.post_handshake_auth is not None:
                    context.post_handshake_auth = True
                self._tls_context = context
            context = self._tls_context
        return HTTPSConnection(_HOST, timeout=timeout, context=context), False

    def release(self, connection: HTTPSConnection) -> None:
        if connection.sock is None:
            connection.close()
            return
        with self._lock:
            if len(self._idle) == _MAX_IDLE:
                self._idle.popleft()[1].close()
            self._idle.append((monotonic(), connection))


_pool = _ConnectionPool()


class _DispatchConnection:
    """Reserve the last successful preflight connection until the order is sent."""

    def __init__(self) -> None:
        self.idle: tuple[float, HTTPSConnection] | None = None

    def borrow(self, timeout: float, *, fresh: bool) -> tuple[HTTPSConnection, bool]:
        cached, self.idle = self.idle, None
        if cached is not None:
            released_at, connection = cached
            if not fresh and monotonic() - released_at < _IDLE_SECONDS and _pool._prepare(connection, timeout):
                return connection, True
            connection.close()
        return _pool.borrow(timeout, fresh=fresh)

    def release(self, connection: HTTPSConnection) -> None:
        if connection.sock is None:
            connection.close()
        else:
            self.idle = monotonic(), connection


_dispatch_connection = local()


@contextmanager
def retain_dispatch_connection():
    previous = getattr(_dispatch_connection, "route", None)
    route = _DispatchConnection()
    _dispatch_connection.route = route
    try:
        yield
    finally:
        _dispatch_connection.route = previous
        if route.idle is not None:
            _pool.release(route.idle[1])


def request_json(url: str, *, method: str = "POST", headers: Mapping[str, str] | None = None,
                 payload: Any = None, timeout: float = 8) -> Any:
    """Send a bounded JSON request to the pinned origin without following redirects."""
    path = url.removeprefix(BASE_URL)
    if method != "POST" or not re.fullmatch(r"/api(?:/[A-Za-z0-9]+)+", path) or path == url:
        raise TransportError("Invalid TopstepX REST endpoint.")
    request_headers = {**(headers or {}), "Accept": "application/json"}
    body = None
    if payload is not None:
        request_headers["Content-Type"] = "application/json"
        body = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode("utf-8")

    pool = getattr(_dispatch_connection, "route", None) or _pool
    for attempt in range(2):
        try:
            connection, reused = pool.borrow(timeout, fresh=attempt == 1)
        except OSError:
            raise TransportError("Platform endpoint could not be reached or timed out.") from None
        reusable = False
        try:
            connection.request(method, path, body=body, headers=request_headers)
            with connection.getresponse() as response:
                status = response.status
                if not 200 <= status < 300:
                    raise TransportError(f"Platform endpoint returned HTTP {status}.", status)
                length = response.length
                if length is not None and length > _MAX_RESPONSE:
                    raise TransportError("Platform response exceeded the size limit.")
                raw = response.read(_MAX_RESPONSE + 1)
                if len(raw) > _MAX_RESPONSE:
                    raise TransportError("Platform response exceeded the size limit.")
                if length is not None and len(raw) != length:
                    raise TransportError("Platform endpoint could not be reached or timed out.")
                try:
                    result = json.loads(raw)
                except (ValueError, UnicodeError):
                    raise TransportError("Platform response was not valid JSON.") from None
                reusable = not response.will_close
            return result
        except (HTTPException, OSError) as exc:
            # A broker can close an idle socket immediately after the check in
            # borrow(). Only known read endpoints may replay on a fresh socket.
            if not (attempt == 0 and reused and path in _READS and isinstance(exc, _CLOSED)):
                raise TransportError("Platform endpoint could not be reached or timed out.") from None
        finally:
            if reusable:
                pool.release(connection)
            else:
                connection.close()
