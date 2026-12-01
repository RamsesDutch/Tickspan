"""Local, immutable rules approved for Shadow sessions."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import RLock

from .shadow_rules import compile_rules


EXAMPLE_STRATEGY = {
    "version": 1,
    "name": "20-bar EMA crossover",
    "timeframe_minutes": 15,
    "entries": [{"side": "long", "when": "close", "condition": {"groups": [[{
        "left": {"kind": "bar", "field": "close", "offset": 0}, "op": "cross_above",
        "right": {"kind": "ema", "field": "close", "period": 20, "offset": 0},
    }]]}}],
    "exits": [{"side": "long", "when": "close", "condition": {"groups": [[{
        "left": {"kind": "bar", "field": "close", "offset": 0}, "op": "cross_below",
        "right": {"kind": "ema", "field": "close", "period": 20, "offset": 0},
    }]]}}],
}


def preview_strategy(rule):
    compiled = compile_rules(rule)
    return {"rule": compiled.definition, "summary": compiled.summary, "warmup_bars": compiled.warmup_bars}


class ShadowStrategies:
    def __init__(self, path: Path | None = None):
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path or ":memory:", check_same_thread=False)
        self._lock = RLock()
        with self._db:
            self._db.execute("""CREATE TABLE IF NOT EXISTS strategies (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, record TEXT NOT NULL
            )""")

    def save(self, rule, *, name=None, description=""):
        if name is not None:
            if not isinstance(rule, dict):
                raise ValueError("Provide a Shadow strategy object.")
            rule = {**rule, "name": name}
        if not isinstance(description, str) or len(description) > 8_000:
            raise ValueError("Keep the strategy description to 8,000 characters.")
        approved = preview_strategy(rule)
        # Address each saved strategy by its exact rules and accompanying notes.
        encoded = json.dumps({"rule": approved["rule"], "description": description.strip()},
                             ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
        identity = sha256(encoded.encode("ascii")).hexdigest()[:32]
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            existing = self._db.execute("SELECT record FROM strategies WHERE id = ?", (identity,)).fetchone()
            if existing is not None:
                return json.loads(existing[0])
            if self._db.execute("SELECT COUNT(*) FROM strategies").fetchone()[0] >= 100:
                raise ValueError("Delete an approved strategy before saving another.")
            created = datetime.now(timezone.utc).isoformat()
            record = {**approved, "id": identity, "name": approved["rule"]["name"],
                      "description": description.strip(), "created_at": created}
            self._db.execute("INSERT INTO strategies VALUES (?, ?, ?)", (identity, created, json.dumps(record)))
        return record

    def get(self, identity):
        if not isinstance(identity, str) or len(identity) != 32:
            raise ValueError("Choose an approved Shadow strategy.")
        with self._lock:
            row = self._db.execute("SELECT record FROM strategies WHERE id = ?", (identity,)).fetchone()
        if row is None:
            raise ValueError("The approved Shadow strategy could not be found.")
        return json.loads(row[0])

    def list(self):
        with self._lock:
            return [json.loads(record) for record, in self._db.execute(
                "SELECT record FROM strategies ORDER BY created_at DESC, id"
            )]

    def delete(self, identity):
        self.get(identity)
        with self._lock, self._db:
            self._db.execute("DELETE FROM strategies WHERE id = ?", (identity,))

    def close(self):
        with self._lock:
            self._db.close()
