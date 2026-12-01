"""Indexed closing fills for the simulated journal, separate from broker records."""

from datetime import datetime, timedelta
import json
from re import fullmatch

from .journal import _day_total, _days, _metrics, _range, _timestamp, _zone
from .platforms.topstepx import FUTURES_CONTRACT, FUTURES_NAME, NQ_SYMBOL


TIMEZONE = "America/New_York"
SOURCES = {"live": "Live observation", "replay": "Recorded replay", "demo": "Synthetic sample"}


def _instrument_label(contract, trade):
    projectx = FUTURES_CONTRACT.fullmatch(contract)
    if projectx is None:
        return contract
    expiry = projectx["expiry"]
    symbol = trade.get("instrument_symbol")
    if isinstance(symbol, str) and fullmatch(r"[A-Z0-9]{1,16}", symbol):
        return symbol + expiry
    name = trade.get("instrument_name")
    native = FUTURES_NAME.fullmatch(name) if isinstance(name, str) else None
    if native is not None:
        return native["root"] + expiry
    code = projectx["symbol"]
    if code == NQ_SYMBOL:
        return "NQ" + expiry
    return code.rsplit(".", 1)[-1] + " " + expiry


def _store(db, session, start=0):
    instrument = {key: session[key] for key in ("instrument_symbol", "instrument_name") if session.get(key)}

    def rows():
        for trade in session["trades"][start:]:
            yield (session["session_id"], trade["trade_id"], _timestamp(trade["exit_at"]), session["mode"],
                   session["contract"], session.get("strategy_name") or "Breakout sample",
                   json.dumps({**trade, **instrument}, allow_nan=False))

    db.executemany("INSERT OR IGNORE INTO shadow_fills VALUES (?, ?, ?, ?, ?, ?, ?)", rows())


class ShadowJournal:
    """Read and write the fill projection under the owning engine's lock."""

    def __init__(self, db, lock):
        self._db = db
        self._lock = lock
        self._projected_session = None
        self._projected_count = 0
        with db:
            db.execute("BEGIN IMMEDIATE")
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'shadow_fills'").fetchone()
            db.execute("""CREATE TABLE IF NOT EXISTS shadow_fills (
                       session_id TEXT NOT NULL, trade_id TEXT NOT NULL, exit_at TEXT NOT NULL,
                       mode TEXT NOT NULL, contract TEXT NOT NULL, strategy TEXT NOT NULL,
                       trade TEXT NOT NULL, PRIMARY KEY (session_id, trade_id))""")
            db.execute("CREATE INDEX IF NOT EXISTS shadow_fills_exit ON shadow_fills(exit_at DESC)")
            if not exists:
                for snapshot, in db.execute("SELECT snapshot FROM sessions"):
                    _store(db, json.loads(snapshot))

    def save(self, payload):
        start = self._projected_count if self._projected_session == payload["session_id"] else 0
        if len(payload["trades"]) > start:
            _store(self._db, payload, start)

    def committed(self, payload):
        self._projected_session = payload["session_id"]
        self._projected_count = len(payload["trades"])

    def overview(self, *, month=None, today=False, source=None, session=None, timezone=TIMEZONE, now=None):
        if not isinstance(timezone, str) or not fullmatch(r"[A-Za-z0-9_+/-]{1,64}", timezone):
            raise ValueError("Choose a supported journal time zone.")
        zone = _zone(timezone)
        if today:
            date = (now or datetime.now(zone)).astimezone(zone).date()
            midnight = datetime.combine(date, datetime.min.time(), tzinfo=zone)
            month, start, end = date.strftime("%Y-%m"), _timestamp(midnight), _timestamp(midnight + timedelta(days=1))
        else:
            month, start, end = _range(month, zone)
        if source and source not in SOURCES:
            raise ValueError("Choose a supported Shadow simulation source.")
        if session and not fullmatch(r"[a-f0-9]{32}", session):
            raise ValueError("Choose a valid Shadow session.")
        sql = "SELECT session_id, mode, contract, strategy, trade FROM shadow_fills WHERE 1"
        parameters = []
        if start is not None:
            sql += " AND exit_at >= ? AND exit_at < ?"
            parameters.extend((start, end))
        if session:
            sql += " AND session_id = ?"
            parameters.append(session)
        with self._lock:
            rows = self._db.execute(
                sql + " ORDER BY exit_at DESC, session_id DESC, LENGTH(trade_id) DESC, trade_id DESC", parameters,
            ).fetchall()
        grouped = {key: [] for key in SOURCES}
        trades = []
        for session_id, mode, contract, strategy, payload in rows:
            trade = json.loads(payload)
            closed_at, opened_at = (datetime.fromisoformat(trade[key]) for key in ("exit_at", "entry_at"))
            fill = {
                **trade, "id": f"{session_id}:{trade['trade_id']}", "account_key": mode,
                "account_label": SOURCES[mode], "strategy_name": strategy, "contract_id": contract,
                "instrument_label": _instrument_label(contract, trade),
                "direction": trade["side"],
                "quantity": trade["contracts"], "currency": "USD", "reason_source": "simulation",
                "duration_seconds": (closed_at - opened_at).total_seconds(),
                "points": round((trade["exit_price"] - trade["entry_price"]) * (1 if trade["side"] == "long" else -1), 8),
            }
            grouped[mode].append(fill)
            if not source or mode == source:
                trades.append(fill)
        accounts = []
        for key, activity in grouped.items():
            accounts.append({"key": key, "label": SOURCES[key], "active": True if key == "live" else None,
                             "currency": "USD", "metrics": {"trades": len(activity),
                             "net_pnl": _day_total(activity, "net_pnl", "USD")}})
        days = _days(trades, zone)
        return {"month": month, "timezone": timezone, "accounts": accounts, "trades": trades,
                "coverage": {}, "metrics": _metrics(trades, days, "USD"), "days": days}
