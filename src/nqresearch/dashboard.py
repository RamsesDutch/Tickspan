"""Serve the research dashboard on the local machine."""

from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from hashlib import blake2s
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import os
from pathlib import Path
from re import fullmatch, sub
from secrets import compare_digest, token_hex, token_urlsafe
from sqlite3 import Error as DatabaseError
from tempfile import SpooledTemporaryFile
from threading import Event, Lock, Thread
from urllib.parse import parse_qs, unquote, urlsplit
import webbrowser

from . import __version__
from .broker_setup import BrokerSetup
from .chart_indicators import CHART_INDICATOR_MAX_BYTES
from .dashboard_journal import DashboardJournal
from .data import load_bars
from .dashboard_research import research_from_run, research_preview
from .dashboard_shadow import DashboardShadow
from .indicator_library import IndicatorLibrary
from .journal import TradeJournal
from .market import LiveMarket
from .market_bars import Interval
from .platforms.base import PlatformError
from .platforms.topstepx_user import stream_user_changes
from .protection import DashboardProtection
from .research_workspace import MAX_FILE_BYTES, MAX_RESEARCH_REQUEST_BYTES, ResearchWorkspace
from .shadow_ai import ShadowAIError
from .shadow_auth import CALLBACK_PATH as CHATGPT_CALLBACK
from .strategy_library import MAX_DEFINITION_BYTES, StrategyLibrary
from .trading import GateError, OrderJournal, TradeController


ASSETS = {
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/market-chart.css": ("market-chart.css", "text/css; charset=utf-8"),
    "/chart-appearance.css": ("chart-appearance.css", "text/css; charset=utf-8"),
    "/chart-trading.css": ("chart-trading.css", "text/css; charset=utf-8"),
    "/chart-alerts.css": ("chart-alerts.css", "text/css; charset=utf-8"),
    "/chart-line-menu.css": ("chart-line-menu.css", "text/css; charset=utf-8"),
    "/market-instruments.css": ("market-instruments.css", "text/css; charset=utf-8"),
    "/panel-resize.css": ("panel-resize.css", "text/css; charset=utf-8"),
    "/position-pnl.css": ("position-pnl.css", "text/css; charset=utf-8"),
    "/chart-indicators.css": ("chart-indicators.css", "text/css; charset=utf-8"),
    "/chart-window.css": ("chart-window.css", "text/css; charset=utf-8"),
    "/market-orders.css": ("market-orders.css", "text/css; charset=utf-8"),
    "/journal.css": ("journal.css", "text/css; charset=utf-8"),
    "/research-studio.css": ("research-studio.css", "text/css; charset=utf-8"),
    "/shadow.css": ("shadow.css", "text/css; charset=utf-8"),
    "/settings.css": ("settings.css", "text/css; charset=utf-8"),
    "/appearance.js": ("appearance.js", "text/javascript; charset=utf-8"),
    "/market-chart.js": ("market-chart.js", "text/javascript; charset=utf-8"),
    "/chart-prices.js": ("chart-prices.js", "text/javascript; charset=utf-8"),
    "/market-instruments.js": ("market-instruments.js", "text/javascript; charset=utf-8"),
    "/panel-resize.js": ("panel-resize.js", "text/javascript; charset=utf-8"),
    "/position-pnl.js": ("position-pnl.js", "text/javascript; charset=utf-8"),
    "/chart-account.js": ("chart-account.js", "text/javascript; charset=utf-8"),
    "/chart-drawings.js": ("chart-drawings.js", "text/javascript; charset=utf-8"),
    "/chart-trading.js": ("chart-trading.js", "text/javascript; charset=utf-8"),
    "/chart-alerts.js": ("chart-alerts.js", "text/javascript; charset=utf-8"),
    "/alert-audio.js": ("alert-audio.js", "text/javascript; charset=utf-8"),
    "/chatgpt-return.js": ("chatgpt-return.js", "text/javascript; charset=utf-8"),
    "/chart-line-menu.js": ("chart-line-menu.js", "text/javascript; charset=utf-8"),
    "/chart-indicators.js": ("chart-indicators.js", "text/javascript; charset=utf-8"),
    "/chart-window.js": ("chart-window.js", "text/javascript; charset=utf-8"),
    "/market-orders.js": ("market-orders.js", "text/javascript; charset=utf-8"),
    "/market-recommendations.js": ("market-recommendations.js", "text/javascript; charset=utf-8"),
    "/journal.js": ("journal.js", "text/javascript; charset=utf-8"),
    "/research-studio.js": ("research-studio.js", "text/javascript; charset=utf-8"),
    "/shadow.js": ("shadow.js", "text/javascript; charset=utf-8"),
    "/settings.js": ("settings.js", "text/javascript; charset=utf-8"),
    "/prices.js": ("prices.js", "text/javascript; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
PAGES = ("market", "journal", "research", "strategies", "shadow", "connections", "settings")
HTML_FRAGMENTS = {
    "__NQ_CHART_ACCOUNT__": "chart-account.html",
    "__NQ_TRADE_TICKET__": "order-ticket.html",
    "__NQ_TRADE_ACCOUNT__": "order-account.html",
    "__NQ_TRADE_DIALOGS__": "order-dialogs.html",
    "__NQ_JOURNAL__": "journal.html",
    "__NQ_RESEARCH_STUDIO__": "research-studio.html",
    "__NQ_SHADOW__": "shadow.html",
    "__NQ_SETTINGS__": "settings.html",
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; img-src 'self' data: blob:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
OAUTH_CALLBACK = "/oauth/ctrader/callback"
OAUTH_RETURN = "/oauth/ctrader/done"
CHATGPT_RETURN = "/oauth/chatgpt/done"
CHATGPT_RETURN_PAGE = (
    b"<!doctype html><html lang=en><head><meta charset=utf-8>"
    b"<meta name=viewport content='width=device-width, initial-scale=1'>"
    b"<title>Return to Tickspan</title><script src='/chatgpt-return.js' defer></script></head>"
    b"<body><main><h1>Returning to Tickspan</h1><p><a href='/shadow'>Open Shadow</a></p></main></body></html>"
)
MAX_SHADOW_REPLAY_REQUEST = 18 * 1024 * 1024
CLIENT_DISCONNECTS = (BrokenPipeError, ConnectionAbortedError, ConnectionResetError)


def _encode(value: dict) -> bytes:
    return json.dumps(value, allow_nan=False, separators=(",", ":"),
                      default=lambda item: item.isoformat()).encode("utf-8")


class _AccountEventLease(Event):
    def __init__(self, shutdown: Event, controller: TradeController, session: int):
        super().__init__()
        self._shutdown = shutdown
        self._controller = controller
        self._session = session

    def is_set(self) -> bool:
        return self._shutdown.is_set() or not self._controller.account_event_current(self._session)


def _watch_account(controller: TradeController, market: LiveMarket, journal: DashboardJournal, shutdown: Event) -> None:
    reconnect = 1
    previous = None
    while not shutdown.is_set():
        source = controller.account_event_source()
        if source is None:
            shutdown.wait(.5)
            continue
        session, account, token = source
        if session != previous:
            previous, reconnect = session, 1
        stop = _AccountEventLease(shutdown, controller, session)

        def changed() -> None:
            update = controller.account_changed(session)
            if update is not None:
                market.notice_account_update(*update)

        def ready() -> None:
            nonlocal reconnect
            reconnect = 1
            changed()
            journal.notify()

        try:
            stream_id = token_hex(16)
            stream_user_changes(token(), account, changed, stop, on_ready=ready, on_trade=journal.notify,
                                on_trade_row=lambda row: journal.ingest_trade(session, account, row, stream_id=stream_id),
                                on_balance=lambda balance: controller.account_balance_changed(session, account, balance))
        except (OSError, PlatformError):
            # The account view continues using its existing REST fallback.
            pass
        finally:
            controller.account_balance_disconnected(session)
        if not stop.is_set():
            for _ in range(reconnect * 2):
                if stop.is_set() or shutdown.wait(.5):
                    break
            reconnect = min(30, reconnect * 2)


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, controller: TradeController, research: dict | Callable[[], dict],
                 brokers: BrokerSetup | None = None, *, market: LiveMarket | None = None,
                 strategies: StrategyLibrary | None = None, indicators: IndicatorLibrary | None = None,
                 journal: TradeJournal | None = None, workspace: ResearchWorkspace | None = None,
                 account_events: bool = False, protection_storage: Path | None = None,
                 protection_writable: bool = False, shadow_db: Path | None = None) -> None:
        self.controller = controller
        self.brokers = brokers if brokers is not None else BrokerSetup(os.environ)
        self.market = market if market is not None else LiveMarket(controller.market_source)
        self.protection = DashboardProtection(controller, self.market, storage=protection_storage,
                                              storage_writable=protection_writable)
        self.strategies = strategies if strategies is not None else StrategyLibrary()
        self.indicators = indicators if indicators is not None else IndicatorLibrary()
        self.journal = DashboardJournal(journal if journal is not None else TradeJournal(), controller)
        self.workspace = workspace if workspace is not None else ResearchWorkspace(None, self.strategies)
        self.shadow = DashboardShadow(controller, self.market, self.journal.store, ledger=shadow_db,
                                      registration=shadow_db.with_suffix(".chatgpt.sqlite3") if shadow_db else None)
        self._reference_study = research if callable(research) else None
        self._reference_bytes = None if callable(research) else _encode(research)
        self._reference_lock = Lock()
        self.csrf = token_urlsafe(32)
        assets = files("nqresearch").joinpath("dashboard_ui")
        self.assets = {path: (assets.joinpath(name).read_bytes(), content_type)
                       for path, (name, content_type) in ASSETS.items()}
        self.asset_versions = {path: "v=" + blake2s(data, digest_size=12).hexdigest()
                               for path, (data, _) in self.assets.items()}
        token = self.csrf.encode("ascii")
        fragments = {marker.encode("ascii"): assets.joinpath(name).read_bytes()
                     for marker, name in HTML_FRAGMENTS.items()}
        shadow_journal = fragments[b"__NQ_JOURNAL__"].replace(
            b' data-page="journal" __NQ_HIDDEN_JOURNAL__', b' data-journal-mode="shadow" data-collapsed="true"',
        ).replace(b'aria-labelledby="journal-title"', b'aria-labelledby="journal-shadow-title"')
        fragments[b"__NQ_SHADOW_JOURNAL__"] = sub(
            rb'( (?:id|aria-labelledby|aria-describedby|aria-controls)=")([^"]+)"',
            lambda match: match[1] + match[2].replace(b"journal-", b"shadow-journal-") + b'"',
            shadow_journal,
        )

        def page_html(name: str) -> bytes:
            template = assets.joinpath(name).read_bytes()
            for marker, fragment in fragments.items():
                template = template.replace(marker, fragment)
            for path, version in self.asset_versions.items():
                template = template.replace(f'"{path}"'.encode(), f'"{path}?{version}"'.encode())
            return template.replace(b"__NQ_CSRF__", token)

        template = page_html("index.html")
        chart = page_html("chart.html")
        self.assets["/chart"] = chart, "text/html; charset=utf-8"
        for page in PAGES:
            data = template
            for section in PAGES:
                marker = f"__NQ_HIDDEN_{section.upper()}__".encode("ascii")
                data = data.replace(marker, b"" if section == page else b"hidden")
            self.assets["/" + page] = data, "text/html; charset=utf-8"
        self.assets["/"] = self.assets["/market"]
        self.assets["/activity"] = self.assets["/connections"]
        super().__init__(("127.0.0.1", port), DashboardHandler)
        self.shadow.restore_observation()
        self._account_shutdown = Event()
        self._account_worker = None
        if account_events:
            self.journal.start()
            self._account_worker = Thread(target=_watch_account,
                                          args=(controller, self.market, self.journal, self._account_shutdown),
                                          name="topstepx-account", daemon=True)
            self._account_worker.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    def reference_study(self) -> bytes:
        with self._reference_lock:
            if self._reference_bytes is None:
                assert self._reference_study is not None
                self._reference_bytes = _encode(self._reference_study())
            return self._reference_bytes

    def server_close(self) -> None:
        self._account_shutdown.set()
        if self._account_worker is not None:
            self._account_worker.join(1)
        self.shadow.close()
        self.journal.close()
        self.market.close()
        self.protection.close()
        super().server_close()


class DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardServer
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, format, *args) -> None:
        # Broker details and repeated dashboard polling belong in the UI audit.
        return

    def _send(self, status: HTTPStatus, data: bytes, content_type: str, *,
              cache_control: str = "no-store", location: str | None = None, etag: str | None = None) -> None:
        if getattr(self, "_awaiting_body", False):
            # An early rejection leaves unread bytes. End this connection before
            # the server can interpret them as another request.
            self.close_connection = True
        self.send_response(status)
        if self.close_connection:
            self.send_header("Connection", "close")
        if status != HTTPStatus.NOT_MODIFIED:
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
        if etag is not None:
            self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        if location is not None:
            self.send_header("Location", location)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", CSP)
        try:
            self.end_headers()
            if data:
                self.wfile.write(data)
        except CLIENT_DISCONNECTS:
            # A tab can cancel before the headers or body reach its socket.
            self.close_connection = True

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        try:
            super().send_error(code, message, explain)
        except CLIENT_DISCONNECTS:
            self.close_connection = True

    def _json(self, status: HTTPStatus, content: dict) -> None:
        self._send(status, _encode(content), "application/json; charset=utf-8")

    def _local_host(self) -> bool:
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        return self.headers.get("Host", "").lower() in allowed

    def _local(self) -> bool:
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin")
        return (
            self._local_host() and (origin is None or origin == f"http://{host}")
            and self.headers.get("Sec-Fetch-Site", "") not in {"cross-site", "same-site"}
        )

    def _authorized(self) -> bool:
        token = self.headers.get("X-NQ-CSRF", "")
        return self._local() and token.isascii() and compare_digest(token, self.server.csrf)

    def do_GET(self) -> None:
        if self.headers.get_all("Content-Length", []) not in ([], ["0"]) or "Transfer-Encoding" in self.headers:
            self.close_connection = True
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Dashboard reads do not accept a request body."})
            return
        try:
            route = urlsplit(self.path)
        except ValueError:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid dashboard URL."})
            return
        path = route.path
        if path == OAUTH_CALLBACK:
            self._oauth_callback(route.query)
            return
        if path == CHATGPT_CALLBACK:
            self._chatgpt_callback(route.query)
            return
        if path == CHATGPT_RETURN and self._local_host():
            # Fetch Metadata continues to mark the OAuth redirect cross-site.
            # Commit a credential-free local document before navigating to Shadow.
            self._send(HTTPStatus.OK, CHATGPT_RETURN_PAGE, "text/html; charset=utf-8")
            return
        if path == OAUTH_RETURN and self._local_host():
            self._send(HTTPStatus.OK, b"<!doctype html><html lang=en><meta charset=utf-8>"
                       b"<title>cTrader authorization</title><h1>cTrader authorization</h1>"
                       b"<p>Return to the dashboard to check the connection. You can close this tab.</p></html>",
                       "text/html; charset=utf-8")
            return
        if not self._local() or (path.startswith("/api/") and not self._authorized()):
            self._json(HTTPStatus.FORBIDDEN, {"error": "Open the dashboard from its local address."})
            return
        if path == "/api/state":
            current = self.server.controller.state()
            state = _encode({**current, "account_financials": self.server.journal.account_financials(current)})
            tag = '"' + blake2s(state, digest_size=16).hexdigest() + '"'
            unchanged = self.headers.get("If-None-Match") == tag
            self._send(HTTPStatus.NOT_MODIFIED if unchanged else HTTPStatus.OK,
                       b"" if unchanged else state, "application/json; charset=utf-8", etag=tag)
        elif path == "/api/protection":
            self._json(HTTPStatus.OK, self.server.protection.read())
        elif path == "/api/market":
            if not route.query:
                self._json(HTTPStatus.OK, self.server.market.read())
            else:
                try:
                    options = parse_qs(route.query, keep_blank_values=True, max_num_fields=4, strict_parsing=True)
                    cursor, = options["after"]
                    if not cursor.isascii() or not cursor.isdecimal() or len(cursor) > 16:
                        raise ValueError
                    chart = None
                    if len(options) != 1:
                        if options.keys() != {"after", "interval", "trade_after", "tail"}:
                            raise ValueError
                        interval, = options["interval"]
                        trade_after, = options["trade_after"]
                        tail, = options["tail"]
                        if not trade_after.isascii() or not trade_after.isdecimal() or len(trade_after) > 16:
                            raise ValueError
                        chart = (Interval.parse(interval).label, int(trade_after), tail)
                except (ValueError, KeyError):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid market update cursor."})
                    return
                try:
                    data = self.server.market.read_changes(int(cursor), chart=chart) if chart else (
                        self.server.market.read_changes(int(cursor)))
                except ValueError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._json(HTTPStatus.OK, data)
        elif path == "/api/instruments":
            try:
                instruments = self.server.controller.instruments()
            except GateError as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            except PlatformError as exc:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
                return
            self._json(HTTPStatus.OK, instruments)
        elif path == "/api/connections/accounts":
            try:
                accounts = self.server.controller.accounts(self.server.brokers.account_choices)
            except GateError as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            except PlatformError as exc:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
                return
            self._json(HTTPStatus.OK, accounts)
        elif path == "/api/indicators":
            self._json(HTTPStatus.OK, self.server.indicators.catalog())
        elif path == "/api/market/bars":
            try:
                options = parse_qs(route.query, keep_blank_values=True, max_num_fields=5, strict_parsing=True)
                if (set(options) - {"interval", "before", "live", "after", "tail"}
                        or any(len(values) != 1 for values in options.values())
                        or ("live" in options and options["live"] != ["1"]) or ("live" in options and "before" in options)):
                    raise ValueError("Invalid chart parameters.")
                patch = {}
                if "after" in options or "tail" in options:
                    after = options.get("after", [""])[0]
                    if not after.isascii() or not after.isdecimal() or len(after) > 16 or "tail" not in options:
                        raise ValueError("Invalid market bar update cursor.")
                    patch = {"after": int(after), "tail": options["tail"][0]}
                bars = self.server.market.bars(options.get("interval", ["5m"])[0],
                                               before=options.get("before", [None])[0], live_only="live" in options,
                                               **patch)
            except ValueError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._json(HTTPStatus.OK, bars)
        elif path == "/api/trade/details":
            try:
                details = self.server.controller.trade_details()
            except GateError as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            except PlatformError as exc:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
                return
            protection = self.server.protection.read()
            if (protection["connection_revision"] == details["connection_revision"]
                    and protection["account"] == details["account"] and protection["contract_id"] == details["contract_id"]):
                details["protection"] = protection
            self._json(HTTPStatus.OK, details)
        elif path == "/api/strategies":
            self._json(HTTPStatus.OK, self.server.strategies.catalog())
        elif path in ("/api/strategies/definition", "/api/strategies/pine"):
            try:
                key = parse_qs(route.query, max_num_fields=2).get("id", [""])[0]
                if path == "/api/strategies/pine":
                    definition = self.server.strategies.pine(key)
                else:
                    definition = self.server.strategies.definition(key)
            except ValueError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._json(HTTPStatus.OK, definition)
        elif path == "/api/broker/schema":
            try:
                platform = parse_qs(route.query, max_num_fields=4).get("platform", [""])[0]
                schema = self.server.brokers.schema(platform)
            except (GateError, ValueError):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Choose a supported broker."})
                return
            if schema["oauth"]:
                schema["redirect_uri"] = self.server.url + OAUTH_CALLBACK
            self._json(HTTPStatus.OK, schema)
        elif path == "/api/research":
            self._send(HTTPStatus.OK, self.server.reference_study(), "application/json; charset=utf-8")
        elif path == "/api/research/workspace":
            self._json(HTTPStatus.OK, self.server.workspace.catalog())
        elif path == "/api/research/fills":
            try:
                values = parse_qs(route.query, strict_parsing=True, max_num_fields=2)
                run, = values["run"]
                window, = values["window"]
                result = self.server.workspace.export_fills(run, window)
            except (KeyError, ValueError) as exc:
                msg = str(exc) if isinstance(exc, ValueError) and str(exc) else "Choose a research run and window."
                self._json(HTTPStatus.BAD_REQUEST, {"error": msg})
                return
            self._send(HTTPStatus.OK, result.encode("utf-8-sig"), "text/csv; charset=utf-8")
        elif path in {"/api/journal", "/api/journal.csv"}:
            self._journal_view(path, route.query)
        elif path == "/api/journal/changes":
            self._journal_changes(route.query)
        elif path == "/api/shadow/journal":
            self._shadow_journal_view(route.query)
        elif path == "/api/shadow/highlight":
            try:
                options = parse_qs(route.query, strict_parsing=True, keep_blank_values=True, max_num_fields=2)
                panel = options.get("panel") == ["1"]
                if options and (not panel or options.keys() - {"panel", "interval"}
                                or len(options.get("interval", ["5m"])) != 1):
                    raise ValueError("Choose a valid Shadow recommendations view.")
                interval = Interval.parse(options.get("interval", ["5m"])[0]) if panel else None
                highlight = self.server.shadow.market_highlight(panel=panel, interval=interval)
            except (ValueError, DatabaseError, OSError) as exc:
                self._shadow_error(exc)
            else:
                self._json(HTTPStatus.OK, highlight)
        elif path == "/api/shadow":
            try:
                options = parse_qs(route.query, strict_parsing=True, max_num_fields=1)
                if options.keys() - {"session"} or any(len(items) != 1 for items in options.values()):
                    raise ValueError("Select one Shadow session.")
                result = self.server.shadow.state(options.get("session", [None])[0])
            except (ValueError, DatabaseError, OSError) as exc:
                self._shadow_error(exc)
            else:
                self._json(HTTPStatus.OK, result)
        elif path in self.server.assets:
            data, content_type = self.server.assets[path]
            version = self.server.asset_versions.get(path)
            cache = "private, max-age=31536000, immutable" if version and route.query == version else "no-store"
            self._send(HTTPStatus.OK, data, content_type, cache_control=cache)
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Page not found."})

    def _journal_changes(self, query: str) -> None:
        try:
            if not query:
                after = ""
            else:
                options = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=1)
                after, = options["after"]
                if after and fullmatch(r"[0-9a-f]{32}", after) is None:
                    raise ValueError
        except (KeyError, ValueError):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid journal update cursor."})
            return
        try:
            cursor = self.server.journal.wait_for_change(after)
        except (DatabaseError, OSError):
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not check for journal updates."})
            return
        self._json(HTTPStatus.OK, {"cursor": cursor})

    def _journal_view(self, path: str, query: str) -> None:
        try:
            options = parse_qs(query, strict_parsing=True, max_num_fields=2)
            if options.keys() - {"account", "month"} or any(len(items) != 1 for items in options.values()):
                raise ValueError("Choose one journal account and month.")
            filters = {key: items[0] for key, items in options.items()}
            filters.setdefault("account", None)
            filters.setdefault("month", None)
            if path == "/api/journal.csv":
                rows = self.server.journal.export(**filters)
                self._send(HTTPStatus.OK, rows.encode("utf-8-sig"), "text/csv; charset=utf-8")
            else:
                tag, summary = self.server.journal.overview(
                    **filters, token=self.server.csrf, previous_tag=self.headers.get("If-None-Match"),
                )
                status = HTTPStatus.NOT_MODIFIED if summary is None else HTTPStatus.OK
                self._send(status, b"" if summary is None else _encode(summary),
                           "application/json; charset=utf-8", etag=tag)
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except (DatabaseError, OSError):
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not read the local trade journal."})

    def _shadow_journal_view(self, query: str) -> None:
        try:
            values = parse_qs(query, strict_parsing=True, max_num_fields=4)
            if values.keys() - {"month", "source", "session", "timezone"} or any(len(items) != 1 for items in values.values()):
                raise ValueError("Choose one Shadow source, session, period and time zone.")
            options = {key: items[0] for key, items in values.items()}
            month = options.pop("month", "today")
            result = self.server.shadow.journal_overview(month=month, today=month == "today", **options)
        except (ValueError, DatabaseError, OSError) as exc:
            self._shadow_error(exc)
        else:
            self._json(HTTPStatus.OK, result)

    def _oauth_callback(self, query: str) -> None:
        if not self._local_host():
            self._json(HTTPStatus.FORBIDDEN, {"error": "Open the dashboard from its local address."})
            return
        try:
            values = parse_qs(query, max_num_fields=8)
            state = values.get("state", [])
            code = values.get("code", [""])
            if len(state) != 1 or len(code) != 1:
                raise GateError("The cTrader authorization attempt could not be verified.")
            self.server.brokers.finish_oauth(state[0], code[0])
        except (GateError, PlatformError, ValueError):
            pass
        # Keep authorization codes out of the rendered URL and page content.
        self._send(HTTPStatus.SEE_OTHER, b"", "text/plain; charset=utf-8", location=self.server.url + OAUTH_RETURN)

    def _chatgpt_callback(self, query: str) -> None:
        if not self._local_host():
            self._json(HTTPStatus.FORBIDDEN, {"error": "Open the dashboard from its local address."})
            return
        try:
            self.server.shadow.auth.finish(query)
        except (ValueError, DatabaseError, OSError):
            # Never render the authorization code or include it in the destination URL.
            pass
        self._send(HTTPStatus.SEE_OTHER, b"", "text/plain; charset=utf-8", location=self.server.url + CHATGPT_RETURN)

    def _shadow_error(self, exc) -> None:
        if isinstance(exc, (DatabaseError, OSError)):
            status, error = HTTPStatus.INTERNAL_SERVER_ERROR, "Shadow could not read or save its local data."
        elif isinstance(exc, (ShadowAIError, PlatformError)):
            status, error = HTTPStatus.BAD_GATEWAY, str(exc)
        else:
            status, error = HTTPStatus.BAD_REQUEST, str(exc)
        self._json(status, {"error": error})

    def _shadow_action(self, path: str) -> None:
        shadow = self.server.shadow
        action = path.removeprefix("/api/shadow/")
        try:
            data = self._payload(MAX_SHADOW_REPLAY_REQUEST if action == "replay" else 32768)
            if action in {"start", "stop", "demo", "replay"}:
                result = shadow.run(action, data)
            elif action == "ai/connect":
                result = shadow.start_chatgpt(self.server.url + CHATGPT_CALLBACK, data.get("registration"))
            elif action == "ai/api-key":
                result = shadow.connect_api()
            elif action == "ai/disconnect":
                result = shadow.disconnect()
            elif action == "ai/models":
                result = shadow.models()
            elif action == "review":
                result = shadow.review(data)
            elif action == "highlight":
                result = shadow.market_review(data)
            elif action in {"strategy/draft", "strategy/preview", "strategy/save", "strategy/delete"}:
                result = shadow.strategy(action.removeprefix("strategy/"), data)
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Shadow action not found."})
                return
        except (GateError, ValueError, DatabaseError, OSError, ShadowAIError, PlatformError) as exc:
            self._shadow_error(exc)
            return
        self._json(HTTPStatus.OK, result)

    def _payload(self, limit: int = 32768) -> dict:
        if self.headers.get_content_type() != "application/json":
            raise GateError("The dashboard expects a JSON request.")
        try:
            length = self._request_length
            if not 1 <= length <= limit:
                raise ValueError("invalid length")
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("incomplete body")
            self._awaiting_body = False
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("invalid object")
            return data
        except (OSError, ValueError, RecursionError):
            raise GateError("Invalid dashboard request.") from None

    def _strategy_action(self, path: str) -> None:
        try:
            if path == "/api/strategies/import":
                # JSON's outer string encoding can escape each input byte.
                data = self._payload(MAX_DEFINITION_BYTES * 6 + 2048)
                result = self.server.strategies.import_definition(data.get("source"), data.get("format", "json"))
            elif path == "/api/strategies/run":
                result = self.server.strategies.run(self._payload().get("id"))
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Strategy action not found."})
                return
        except (GateError, ValueError) as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except OSError:
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not save to the local strategy library."})
            return
        self._json(HTTPStatus.OK, result)

    def _indicator_action(self, path: str) -> None:
        try:
            if path == "/api/indicators/import":
                data = self._payload(CHART_INDICATOR_MAX_BYTES * 6 + 2048)
                result = self.server.indicators.import_source(data.get("source"))
            elif path == "/api/indicators/remove":
                result = self.server.indicators.remove(self._payload().get("id"))
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Indicator action not found."})
                return
        except (GateError, ValueError) as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except OSError:
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not update the local indicator library."})
            return
        self._json(HTTPStatus.OK, result)

    def _workspace_file(self, path: str) -> dict:
        if self.headers.get_content_type() != "application/octet-stream":
            raise ValueError("Choose a historical data file.")
        metadata = self.headers.get("X-NQ-Research", "")
        try:
            length = self._request_length
            if not 1 <= len(metadata) <= 12_000 or length < 1:
                raise ValueError
            request = json.loads(unquote(metadata, errors="strict"))
            if not isinstance(request, dict):
                raise ValueError
        except (ValueError, RecursionError):
            raise ValueError("Invalid research file metadata.") from None
        if length > MAX_FILE_BYTES:
            raise ValueError(f"Historical data files must be at most {MAX_FILE_BYTES // (1024 * 1024):,} MiB.")
        workspace = self.server.workspace
        if not workspace.upload_lock.acquire(blocking=False):
            raise ValueError("A dataset is already being opened. Wait for it to finish.")
        try:
            with SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b") as source:
                remaining = length
                while remaining:
                    try:
                        chunk = self.rfile.read(min(remaining, 1024 * 1024))
                    except (ConnectionError, TimeoutError):
                        raise ValueError("The upload was interrupted. Choose the file again.") from None
                    if not chunk:
                        raise ValueError("The upload was interrupted. Choose the file again.")
                    source.write(chunk)
                    remaining -= len(chunk)
                self._awaiting_body = False
                source.seek(0)
                if path == "/api/research/inspect":
                    return workspace.inspect(source, request)
                return workspace.upload(source, request)
        finally:
            workspace.upload_lock.release()

    def _workspace_action(self, path: str) -> None:
        try:
            if path in {"/api/research/inspect", "/api/research/upload"}:
                result = self._workspace_file(path)
            elif path == "/api/research/import":
                result = self.server.workspace.import_dataset(self._payload(MAX_RESEARCH_REQUEST_BYTES))
            elif path == "/api/research/run":
                result = self.server.workspace.run(self._payload())
            elif path == "/api/research/remove":
                result = self.server.workspace.remove(self._payload())
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Research action not found."})
                return
        except (GateError, ValueError) as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except OSError:
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not read or write the local research data."})
            return
        self._json(HTTPStatus.OK, result)

    def _journal_action(self, path: str) -> None:
        try:
            data = self._payload()
        except GateError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        try:
            if path == "/api/journal/sync":
                result = self.server.journal.sync(data)
            elif path == "/api/journal/annotate":
                result = self.server.journal.store.annotate(data.get("trade_id"), data.get("reason"), data.get("note"))
                self.server.journal.notify()
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Journal action not found."})
                return
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except GateError as exc:
            self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
            return
        except PlatformError as exc:
            self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
            return
        except (DatabaseError, OSError):
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not update the local trade journal."})
            return
        self._json(HTTPStatus.OK, result)

    def do_POST(self) -> None:
        self._awaiting_body = True
        if not self._authorized():
            self._json(HTTPStatus.FORBIDDEN, {"error": "Dashboard authorization token is required."})
            return
        try:
            length, = self.headers.get_all("Content-Length", [])
            if ("Transfer-Encoding" in self.headers or not length.isascii() or not length.isdecimal()
                    or len(length) > 10):
                raise ValueError
            self._request_length = int(length)
            path = urlsplit(self.path).path
        except ValueError:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid dashboard request."})
            return
        controller = self.server.controller
        if path.startswith("/api/strategies/"):
            self._strategy_action(path)
            return
        if path.startswith("/api/indicators/"):
            self._indicator_action(path)
            return
        if path.startswith("/api/research/"):
            self._workspace_action(path)
            return
        if path.startswith("/api/journal/"):
            self._journal_action(path)
            return
        if path.startswith("/api/shadow/"):
            self._shadow_action(path)
            return
        try:
            data = self._payload()
            if path == "/api/market/start":
                response = self.server.market.start()
            elif path == "/api/market/pause":
                response = self.server.market.pause()
            elif path == "/api/instrument/select":
                resume = self.server.market.read()["can_pause"]
                state = controller.select_instrument(data.get("instrument"), data.get("revision"))
                revision = state["connection_revision"]
                market = (self.server.market.start(expected_revision=revision) if resume
                          else self.server.market.read())
                response = {"state": state, "market": market}
            elif path == "/api/connect":
                response = controller.connect(data.get("platform"), preserve_instrument=data.get("refresh") is True)
            elif path == "/api/connections/account":
                resume = self.server.market.read()["can_pause"]
                state = controller.select_account(data.get("account_id"), data.get("revision"),
                                                  self.server.brokers.prepare_account)
                if resume:
                    self.server.market.start(expected_revision=state["connection_revision"])
                else:
                    self.server.market.read()
                response = {"state": state}
            elif path == "/api/broker/setup":
                platform = data.get("platform")
                if platform == "paper":
                    raise GateError("Select the paper simulator from Connections.")
                response = controller.connect(
                    platform, prepare=lambda: self.server.brokers.prepare(platform, data.get("settings")),
                )
            elif path == "/api/broker/forget":
                platform = data.get("platform")
                response = controller.forget(platform, lambda: self.server.brokers.forget(platform))
            elif path == "/api/broker/oauth":
                controller.disarm()
                response = {"url": self.server.brokers.start_oauth(
                    data.get("platform"), data.get("settings"), self.server.url + OAUTH_CALLBACK,
                )}
            elif path == "/api/arm":
                response = controller.arm(
                    data.get("confirm"), expected_connection_revision=data.get("expected_connection_revision"),
                    expected_authorization_generation=data.get("expected_authorization_generation"),
                )
            elif path == "/api/disarm":
                response = controller.disarm()
            elif path == "/api/order-limit":
                response = {"state": controller.set_order_limit(
                    data.get("max_contracts"), expected_connection_revision=data.get("expected_connection_revision"),
                    expected_authorization_generation=data.get("expected_authorization_generation"),
                )}
            elif path == "/api/preview":
                response = controller.preview(
                    data.get("side"), data.get("quantity"), kind=data.get("kind", "market"),
                    price=data.get("price"), stop_loss_ticks=data.get("stop_loss_ticks"),
                    take_profit_ticks=data.get("take_profit_ticks"),
                    expected_connection_revision=data.get("expected_connection_revision"),
                    expected_authorization_generation=data.get("expected_authorization_generation"),
                )
            elif path == "/api/order":
                response = controller.order(data.get("token"))
            elif path == "/api/order/place":
                response = controller.place(data)
            elif path == "/api/trade/manage":
                response = controller.manage(data)
            elif path == "/api/protection":
                response = self.server.protection.configure(data)
            elif path == "/api/protection/rearm":
                response = self.server.protection.rearm(data)
            elif path == "/api/protection/cancel":
                response = self.server.protection.cancel(data)
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Action not found."})
                return
        except GateError as exc:
            self._json(HTTPStatus.CONFLICT, {"error": str(exc), "state": controller.state()})
            return
        except Exception:
            if path.startswith("/api/market/"):
                self._json(HTTPStatus.BAD_GATEWAY, {"error": "The market feed action could not be verified."})
                return
            self._json(HTTPStatus.BAD_GATEWAY, {"error": "The platform action could not be verified.",
                                                "state": controller.disarm()})
            return
        if path in {"/api/disarm", "/api/connect", "/api/instrument/select", "/api/connections/account",
                    "/api/broker/setup", "/api/broker/forget",
                    "/api/broker/oauth", "/api/market/pause", "/api/order", "/api/order/place", "/api/trade/manage"}:
            self.server.protection.read()
        if path in {"/api/connect", "/api/connections/account", "/api/broker/setup", "/api/broker/forget"}:
            self.server.journal.notify()
        self._json(HTTPStatus.OK, response)


@contextmanager
def _claim_journal(path: Path):
    """Hold a cross-platform process lock while a broker-enabled dashboard runs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with lock_path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise GateError("Another dashboard is already using this broker order journal.") from None
        yield OrderJournal(path)


def serve_dashboard(args) -> None:
    """Start a loopback-only dashboard. No broker route is armed at startup."""
    if args.reconciled_order and not args.allow_broker_orders:
        raise ValueError("Resolving a broker journal entry requires --allow-broker-orders.")
    if not 0 <= args.port <= 65535:
        raise ValueError("Dashboard port must be between 0 and 65535.")
    research = research_from_run(args.research_dir) if args.research_dir else research_preview
    strategies = StrategyLibrary(
        args.strategy_dir.expanduser(), bars=load_bars(args.strategy_data) if args.strategy_data else None,
        synthetic=args.strategy_data is None,
    )
    indicators = IndicatorLibrary(args.indicator_dir.expanduser())
    workspace = ResearchWorkspace(args.research_data_dir.expanduser(), strategies)
    order_journal = args.order_journal.expanduser().resolve()
    protection_path = order_journal.with_name(order_journal.name + ".protection.json")
    access = _claim_journal(order_journal) if args.allow_broker_orders else nullcontext()
    try:
        with access as journal:
            trade_journal = TradeJournal(args.journal_db.expanduser())
            for request in args.reconciled_order:
                journal.reconcile(request)
            brokers = BrokerSetup(os.environ)
            controller = TradeController(brokers.adapter, max_contracts=args.max_contracts, journal=journal)
            with DashboardServer(args.port, controller, research, brokers, strategies=strategies,
                                 indicators=indicators, journal=trade_journal, workspace=workspace,
                                 account_events=True, protection_storage=protection_path,
                                 protection_writable=args.allow_broker_orders,
                                 shadow_db=args.shadow_db.expanduser()) as server:
                print(f"Tickspan {__version__}: {server.url} (order placement OFF)", flush=True)
                if args.open:
                    webbrowser.open(server.url)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    controller.disarm()
    except GateError as exc:
        raise ValueError(str(exc)) from None
    except DatabaseError:
        raise ValueError("The local trade journal database could not be opened.") from None
