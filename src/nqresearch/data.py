"""Validate daily NQ inputs and assemble explicit rolls from vendor bars."""

from collections.abc import Iterator, Sequence
import csv
from dataclasses import replace
from datetime import date, timedelta
from hashlib import sha256
from io import StringIO
import json
from math import exp, isfinite, sin
from pathlib import Path
from random import Random
import re
from typing import TextIO

from .models import Bar, TICK_SIZE

CONTRACT_FIELDS = ("session", "contract", "open", "close")
ACTIVE_FIELDS = (*CONTRACT_FIELDS, "roll_exit_open")
RANGE_FIELDS = ("high", "low")
SCHEDULE_FIELDS = ("session", "contract")
QUARTERS = "HMUZ"
CONTRACT_PATTERN = re.compile(r"NQ([HMUZ])([0-9]{4}|[0-9]{2})")


def _rows(
    path: Path, required: tuple[str, ...], *, with_optional_range: bool = False,
) -> Iterator[tuple[int, dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from _csv_rows(stream, path.name, required, with_optional_range=with_optional_range)


def _csv_rows(
    stream: TextIO, label: str, required: tuple[str, ...], *, with_optional_range: bool,
) -> Iterator[tuple[int, dict[str, str]]]:
    reader = csv.DictReader(stream, strict=True)
    fields = reader.fieldnames
    if fields is None or len(set(fields)) != len(fields) or not set(required).issubset(fields):
        raise ValueError(f"{label} needs unique CSV columns including {', '.join(required)}")
    if with_optional_range:
        present = set(fields).intersection(RANGE_FIELDS)
        if present and len(present) != len(RANGE_FIELDS):
            raise ValueError(f"{label} must include both high and low columns when using OHLC data")
        if present:
            required = (*required, *RANGE_FIELDS)
    for row in reader:
        if None in row or any(row[field] is None for field in required):
            raise ValueError(f"{label}:{reader.line_num}: malformed row")
        yield reader.line_num, row


def _session(raw: str) -> date:
    value = date.fromisoformat(raw)
    if value.isoformat() != raw:
        raise ValueError(f"session must be YYYY-MM-DD, got {raw!r}")
    return value


def _series(raw: str, session: date) -> str:
    match = CONTRACT_PATTERN.fullmatch(raw.strip().upper())
    if match is None:
        raise ValueError(f"expected a quarterly NQ contract such as NQH2025, got {raw!r}")
    month, year_text = match.groups()
    year = int(year_text)
    if len(year_text) == 2:
        century = session.year // 100 * 100
        year = min(
            (century - 100 + year, century + year, century + 100 + year),
            key=lambda candidate: abs(candidate - session.year),
        )
    if not 1 <= year <= 9999:
        raise ValueError(f"invalid year in contract {raw!r}")
    return f"NQ{month}{year:04d}"


def _price(raw: str) -> float:
    value = float(raw)
    if not isfinite(value) or value <= 0 or value % TICK_SIZE:
        raise ValueError(f"expected a positive NQ price on the {TICK_SIZE} tick grid, got {raw!r}")
    return value


def _optional_price(raw: str) -> float | None:
    return _price(raw) if raw.strip() else None


def _key(row: dict[str, str]) -> tuple[date, str]:
    session = _session(row["session"])
    return session, _series(row["contract"], session)


def _read_bar(row: dict[str, str], session: date, contract: str, *, active: bool = False) -> Bar:
    return Bar(
        session, contract, _price(row["open"]), _price(row["close"]),
        roll_exit_open=_optional_price(row["roll_exit_open"]) if active else None,
        high=_optional_price(row.get("high", "")), low=_optional_price(row.get("low", "")),
    )


def _expiry_key(contract: str) -> tuple[int, int]:
    return int(contract[3:]), QUARTERS.index(contract[2])


def _validate_step(bar: Bar, previous: Bar | None) -> None:
    if previous is not None and bar.session <= previous.session:
        raise ValueError("session dates must strictly increase")
    rolls = previous is not None and bar.contract != previous.contract
    if rolls:
        if _expiry_key(bar.contract) <= _expiry_key(previous.contract):
            raise ValueError("active contracts must roll forward in expiration order")
        if bar.roll_exit_open is None:
            raise ValueError(f"roll requires {previous.contract}'s open in roll_exit_open")
    elif bar.roll_exit_open is not None:
        raise ValueError("roll_exit_open must be blank on the first session and non-roll sessions")


def load_bars(path: Path) -> tuple[Bar, ...]:
    """Read an active-contract ledger with the outgoing open on each roll."""
    return _active_bars(_rows(path, ACTIVE_FIELDS, with_optional_range=True), path.name)


def parse_bars(source: str, *, session_limit: int) -> tuple[Bar, ...]:
    """Read an uploaded ledger using the same validation as local CSV files."""
    label = "Daily NQ CSV"
    with StringIO(source.removeprefix("\ufeff"), newline="") as stream:
        rows = _csv_rows(stream, label, ACTIVE_FIELDS, with_optional_range=True)
        return _active_bars(rows, label, session_limit=session_limit)


def _active_bars(rows: Iterator[tuple[int, dict[str, str]]], label: str, *,
                 session_limit: int | None = None) -> tuple[Bar, ...]:
    bars: list[Bar] = []
    for line, row in rows:
        if session_limit is not None and len(bars) >= session_limit:
            raise ValueError(f"{label} is limited to {session_limit:,} sessions")
        try:
            session, contract = _key(row)
            bar = _read_bar(row, session, contract, active=True)
            _validate_step(bar, bars[-1] if bars else None)
        except ValueError as exc:
            raise ValueError(f"{label}:{line}: {exc}") from exc
        bars.append(bar)
    if not bars:
        raise ValueError(f"{label} contains no sessions")
    return tuple(bars)


def bars_fingerprint(bars: Sequence[Bar]) -> str:
    """Identify normalized, validated prices independently of CSV spelling."""
    digest = sha256()
    for bar in bars:
        fields = [bar.session.isoformat(), bar.contract, bar.open, bar.close, bar.roll_exit_open]
        if bar.high is not None or bar.low is not None:
            fields.extend((bar.high, bar.low))
        line = json.dumps(fields, allow_nan=False, separators=(",", ":"))
        digest.update(line.encode("utf-8") + b"\n")
    return digest.hexdigest()


def prepare_bars(contracts: Path, schedule: Path) -> tuple[Bar, ...]:
    """Join per-contract prices with a user-specified, pre-open roll schedule."""
    quotes: dict[tuple[date, str], Bar] = {}
    for line, row in _rows(contracts, CONTRACT_FIELDS, with_optional_range=True):
        try:
            quote = _key(row)
            if quote in quotes:
                raise ValueError(f"duplicate quote for {quote[1]} on {quote[0]}")
            quotes[quote] = _read_bar(row, *quote)
        except ValueError as exc:
            raise ValueError(f"{contracts.name}:{line}: {exc}") from exc

    bars: list[Bar] = []
    for line, row in _rows(schedule, SCHEDULE_FIELDS):
        try:
            session, contract = _key(row)
            bar = quotes[session, contract]
            previous = bars[-1] if bars else None
            if previous is not None and previous.contract != contract:
                bar = replace(bar, roll_exit_open=quotes[session, previous.contract].open)
            _validate_step(bar, previous)
        except KeyError as exc:
            missing_session, missing_contract = exc.args[0]
            raise ValueError(
                f"{schedule.name}:{line}: no quote for {missing_contract} on {missing_session}"
            ) from exc
        except ValueError as exc:
            raise ValueError(f"{schedule.name}:{line}: {exc}") from exc
        bars.append(bar)
    if not bars:
        raise ValueError(f"{schedule.name} contains no sessions")
    return tuple(bars)


def write_bars(path: Path, bars: Sequence[Bar]) -> None:
    """Write prices on the tick grid with a blank non-roll field."""
    include_range = any(bar.high is not None for bar in bars)
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow((*ACTIVE_FIELDS, *RANGE_FIELDS) if include_range else ACTIVE_FIELDS)
        for bar in bars:
            row = (bar.session.isoformat(), bar.contract, bar.open, bar.close, bar.roll_exit_open)
            writer.writerow((*row, bar.high, bar.low) if include_range else row)


def demo_bars(sessions: int, seed: int) -> tuple[Bar, ...]:
    """Generate weekday-only toy regimes with intentional term-basis gaps."""
    random = Random(seed)
    ranges = Random(f"NQ demonstration OHLC ranges {seed}")
    session = date(2015, 1, 2)
    level = 12_000.0
    previous_contract: str | None = None
    bars = []

    for index in range(sessions):
        while session.weekday() >= 5:
            session += timedelta(days=1)

        # The demo rolls on the first weekday of each expiry month.
        quarter_number = session.year * 4 + session.month // 3
        year, quarter = divmod(quarter_number, 4)
        contract = f"NQ{QUARTERS[quarter]}{year}"
        open_level = level * exp(random.gauss(0, 0.0035))
        volatility = 0.009 + 0.005 * (1 + sin(index / 109))
        drift = (0.0012, -0.0009, 0.0003, 0.0015)[index // 250 % 4]
        level = open_level * exp(drift + random.gauss(0, volatility))

        # Alternate term basis across expiries, creating real-looking roll gaps.
        basis = (quarter_number % 5 - 2) * 28.0
        roll_exit_open = None
        if previous_contract is not None and contract != previous_contract:
            outgoing_basis = ((quarter_number - 1) % 5 - 2) * 28.0
            roll_exit_open = _rounded(open_level + outgoing_basis)
        open_price = _rounded(open_level + basis)
        close_price = _rounded(level + basis)
        # A separate generator preserves the existing demo price path and rolls.
        high = _rounded(max(open_price, close_price) * exp(abs(ranges.gauss(0, volatility / 2))))
        low = _rounded(min(open_price, close_price) * exp(-abs(ranges.gauss(0, volatility / 2))))
        bars.append(Bar(session, contract, open_price, close_price, roll_exit_open, high, low))
        previous_contract = contract
        session += timedelta(days=1)
    return tuple(bars)


def _rounded(price: float) -> float:
    return max(TICK_SIZE, round(price / TICK_SIZE) * TICK_SIZE)
