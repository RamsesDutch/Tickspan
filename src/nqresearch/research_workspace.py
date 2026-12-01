"""Local datasets and reproducible experiments for the dashboard."""

from bisect import bisect_left, bisect_right
import csv
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timezone
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from re import fullmatch
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import BinaryIO

from .data import bars_fingerprint, parse_bars
from .engine import BacktestResult, Fill
from .metrics import Metrics, summarize
from .models import Bar, Settings
from .research_data import (
    MAX_BARS, MAX_UPLOAD_BYTES as MAX_FILE_BYTES, SUPPORTED_EXTENSIONS, inspect_research_data,
    parse_research_data,
)
from .research_trades import analyze_trades
from .strategy_library import StrategyLibrary
from .study import build_study, study_start

MAX_UPLOAD_BYTES = 1_048_576
MAX_RESEARCH_REQUEST_BYTES = 6 * MAX_UPLOAD_BYTES + 4096
MAX_SESSIONS = 12_000
MAX_DATASETS = 24
MAX_PRICE = 1_000_000
MAX_RUN_BARS = 130_000
MAX_CHART_POINTS = 1_800
MAX_REPORT_FILLS = 400
INSTRUMENT_PRESETS = {
    "NQ": ("E-mini Nasdaq-100", .25, 20),
    "MNQ": ("Micro E-mini Nasdaq-100", .25, 2),
    "ES": ("E-mini S&P 500", .25, 50),
    "MES": ("Micro E-mini S&P 500", .25, 5),
    "GC": ("COMEX Gold", .1, 100),
    "MGC": ("Micro Gold", .1, 10),
    "CL": ("WTI Crude Oil", .01, 1000),
    "MCL": ("Micro WTI Crude Oil", .01, 100),
}
LIMITS = {
    "initial_equity": {"min": 1, "max": 1_000_000_000},
    "commission": {"min": 0, "max": 10_000},
    "slippage_ticks": {"min": 0, "max": 100},
    "holdout_percent": {"min": 1, "max": 99},
    "tick_size": {"min": 0.000000000001, "max": 1_000_000},
    "point_value": {"min": 0.000000000001, "max": 1_000_000},
    "max_contracts": {"min": 1, "max": 1_000_000},
    "max_leverage": {"min": 0.01, "max": 1_000},
    "periods_per_year": {"min": 1, "max": 100_000_000},
    "target_vol": {"min": 0.001, "max": 10},
    "vol_window": {"min": 2, "max": 1_000},
}
ASSUMPTIONS = (
    "Signals use completed bars. Rebalances execute at the next bar open.",
    "Periods restart flat with the same starting capital and retain earlier bars for signal warmup.",
    "The holdout follows development chronologically. Keep strategy rules fixed before evaluating it.",
    "Costs are per contract per side. Open positions are marked to the final close of each period.",
    "Position sizing uses whole units and the selected position and notional limits. Contract economics and costs use one currency.",
    "Continuous prices are used as supplied. For dated contract changes, provide the outgoing contract open.",
    "Cost sensitivity compares slippage scenarios over the full evaluation period.",
)
CSV_EXAMPLE = (
    "session,contract,open,close,roll_exit_open,high,low\n"
    "2025-03-12,NQH2025,19750.00,19800.00,,19820.00,19740.00\n"
    "2025-03-13,NQM2025,19900.00,19910.00,19795.00,19940.00,19870.00\n"
)


@dataclass(frozen=True, slots=True)
class Dataset:
    id: str
    label: str
    source: str
    bars: tuple[Bar, ...] | None
    fingerprint: str
    details: dict

    def summary(self) -> dict:
        return {
            "id": self.id, "label": self.label, "source": self.source,
            "synthetic": self.source == "synthetic", "fingerprint": self.fingerprint,
            **self.details,
        }


def _instrument_details(symbol: str, options: dict) -> dict:
    currency = options.get("currency", "USD")
    if not isinstance(currency, str) or not fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Choose a three-letter result currency, such as USD or EUR.")
    _, default_tick, default_value = INSTRUMENT_PRESETS.get(symbol, ("", .01, 1))
    tick_size = float(_request_number(options, "tick_size", default_tick))
    point_value = float(_request_number(options, "point_value", default_value))
    return {"symbol": symbol, "instrument": symbol, "currency": currency,
            "tick_size": tick_size, "point_value": point_value, "tick_value": tick_size * point_value}


def _dataset_details(bars: tuple[Bar, ...], economics: dict, *, interval_seconds=None, input_rows=None, **extra) -> dict:
    first, last = bars[0].session, bars[-1].session
    intraday = isinstance(first, datetime)
    elapsed_days = (last - first).days
    rate = 252
    if intraday:
        if elapsed_days < 7:
            dates = sum(index == 0 or bar.session.date() != bars[index - 1].session.date()
                        for index, bar in enumerate(bars))
            rate = 252 * len(bars) / dates
        else:
            rate = (len(bars) - 1) * 365.2425 / ((last - first).total_seconds() / 86400)
    return {
        **economics, "sessions": len(bars), "first_session": first.isoformat(), "last_session": last.isoformat(),
        "has_ohlc": all(bar.high is not None and bar.low is not None for bar in bars),
        "intraday": intraday, "interval_seconds": interval_seconds, "input_rows": input_rows or len(bars),
        "periods_per_year": max(1, min(round(rate), LIMITS["periods_per_year"]["max"])), **extra,
    }


def _upload(name: object, source: object) -> Dataset:
    if not isinstance(name, str) or not isinstance(source, str):
        raise ValueError("Choose a daily NQ CSV file to import.")
    label = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not label.lower().endswith(".csv") or not label.isprintable() or not 5 <= len(label) <= 120:
        raise ValueError("Choose a .csv file with a name of at most 120 characters.")
    try:
        encoded = source.encode("utf-8")
        label.encode("utf-8")
    except UnicodeError:
        raise ValueError("Use a valid UTF-8 CSV file and file name.") from None
    if len(encoded) > MAX_UPLOAD_BYTES:
        raise ValueError(f"Daily NQ CSV files must be at most {MAX_UPLOAD_BYTES:,} bytes.")
    try:
        bars = parse_bars(source, session_limit=MAX_SESSIONS)
    except csv.Error as exc:
        raise ValueError(f"Invalid daily NQ CSV: {exc}") from None
    except ValueError as exc:
        raise ValueError(str(exc)[:300]) from None
    if any(price is not None and price > MAX_PRICE for bar in bars
           for price in (bar.open, bar.high, bar.low, bar.close, bar.roll_exit_open)):
        raise ValueError(f"NQ prices must be at most {MAX_PRICE:,}.")
    if len(bars) < 2:
        raise ValueError("A dataset needs at least two daily sessions.")
    fingerprint = bars_fingerprint(bars)
    return Dataset(f"csv-{fingerprint}", label, "uploaded", bars, fingerprint,
                   _dataset_details(bars, _instrument_details("NQ", {}), interval_seconds=86400))


def _request_number(request: dict, key: str, fallback: int | float, *, integer: bool = False) -> int | float:
    value = request.get(key, fallback)
    limits = LIMITS[key]
    lower, upper = limits["min"], limits["max"]
    allowed = (int,) if integer else (int, float)
    if type(value) not in allowed or not lower <= value <= upper:
        label = key.replace("_", " ").capitalize()
        raise ValueError(f"{label} must be {'an integer' if integer else 'a number'} from {lower:,} to {upper:,}.")
    return value


def _request_date(request: dict, key: str) -> date | None:
    value = request.get(key)
    if value is None or value == "":
        return None
    label = key.replace("_", " ").capitalize()
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError(f"{label} must use YYYY-MM-DD.")
    try:
        session = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label} must use YYYY-MM-DD.") from None
    if session.isoformat() != value:
        raise ValueError(f"{label} must use YYYY-MM-DD.")
    return session


def _metric_values(value: Metrics) -> dict:
    metrics = asdict(value)
    for field in ("first_session", "last_session"):
        if metrics[field] is not None:
            metrics[field] = metrics[field].isoformat()
    return metrics


def _fill_values(fill: Fill, bars: tuple[Bar, ...], start: int, indexes: list[int]) -> dict:
    offset = bisect_left(bars, fill.session, lo=start, hi=start + indexes[-1], key=lambda bar: bar.session) - start + 1
    point = bisect_left(indexes, offset)
    if offset == indexes[point]:
        chart_index = point
    else:
        previous, following = indexes[point - 1], indexes[point]
        chart_index = point - 1 + (offset - previous) / (following - previous)
    return {**asdict(fill), "session": fill.session.isoformat(), "chart_index": chart_index}


def _window(primary: str, results: dict[str, BacktestResult], labels: dict[str, str],
            bars: tuple[Bar, ...], start: int, metrics: dict[str, Metrics] | None = None) -> dict:
    result = results[primary]
    initial = result.settings.initial_equity
    count = len(result.rows)
    points = min(count + 1, MAX_CHART_POINTS)
    indexes = [point * count // (points - 1) for point in range(points)]
    series = []
    for key, compared in results.items():
        equity, declines = [initial], [0.0]
        peak = initial
        pending_indexes = iter(indexes[1:])
        next_index = next(pending_indexes, None)
        for index, row in enumerate(compared.rows, start=1):
            if row.equity > peak:
                peak = row.equity
            if index == next_index:
                equity.append(row.equity)
                declines.append((peak - row.equity) / peak)
                next_index = next(pending_indexes, None)
        series.append({"id": key, "label": labels[key], "equity": equity, "drawdown": declines,
                       "metrics": _metric_values(metrics[key] if metrics is not None else summarize(compared))})
    return {
        "dates": [bars[start - 1 + index].session.isoformat() for index in indexes],
        "price": [bars[start - 1 + index].close for index in indexes],
        "first_session": result.rows[0].session.isoformat(), "last_session": result.rows[-1].session.isoformat(),
        "series": series, "fills": [_fill_values(fill, bars, start, indexes) for fill in result.fills[:MAX_REPORT_FILLS]],
        "fill_count": len(result.fills), "bar_count": count, "trade_stats": analyze_trades(result),
        "ending_position": result.rows[-1].position, "insolvent": result.insolvent,
    }


class ResearchWorkspace:
    def __init__(self, directory: Path | None, strategies: StrategyLibrary) -> None:
        self._directory = directory
        self._strategies = strategies
        self._lock = Lock()
        self._run_lock = Lock()
        self._upload_lock = Lock()
        self._cached_bars: tuple[str, tuple[Bar, ...]] | None = None
        self._last_run: tuple[str, dict, dict] | None = None
        bars, info = strategies.dataset()
        source = "synthetic" if info["synthetic"] else "configured"
        default = Dataset(source, info["label"], source, bars, info["fingerprint"],
                          _dataset_details(bars, _instrument_details("NQ", {}), interval_seconds=86400))
        self._default_id = default.id
        self._datasets = {default.id: default}
        if source == "configured":
            demo_bars, demo_info = StrategyLibrary().dataset()
            self._datasets["synthetic"] = Dataset(
                "synthetic", demo_info["label"], "synthetic", demo_bars, demo_info["fingerprint"],
                _dataset_details(demo_bars, _instrument_details("NQ", {}), interval_seconds=86400),
            )
        self._dataset_limit = MAX_DATASETS + len(self._datasets)
        if directory is not None and directory.exists():
            self._restore(directory)

    @property
    def upload_lock(self) -> Lock:
        return self._upload_lock

    def _restore(self, directory: Path) -> None:
        for path in sorted(directory.glob("csv-*.json")):
            if len(self._datasets) >= self._dataset_limit:
                break
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                with path.open("rb") as stream:
                    raw = stream.read(MAX_RESEARCH_REQUEST_BYTES + 1)
                if len(raw) > MAX_RESEARCH_REQUEST_BYTES:
                    continue
                data = json.loads(raw)
                if not isinstance(data, dict):
                    continue
                item = _upload(data.get("name"), data.get("source"))
                if path.name == f"{item.id}.json":
                    self._datasets[item.id] = item
            except (OSError, ValueError, RecursionError):
                continue
        for path in sorted(directory.glob("data-*.json")):
            if len(self._datasets) >= self._dataset_limit:
                break
            try:
                metadata = self._raw_metadata(path)
                dataset = metadata["dataset"]
                raw_path = directory / (path.stem + ".bars")
                if (dataset["id"] != path.stem or raw_path.is_symlink() or not raw_path.is_file()
                        or not 1 <= raw_path.stat().st_size <= MAX_FILE_BYTES):
                    continue
                self._datasets[path.stem] = Dataset(path.stem, dataset["label"], "uploaded", None,
                                                   dataset["fingerprint"], dataset["details"])
            except (OSError, KeyError, TypeError, ValueError, RecursionError):
                continue

    @staticmethod
    def _raw_metadata(path: Path) -> dict:
        if path.is_symlink() or not fullmatch(r"data-[0-9a-f]{64}\.json", path.name):
            raise ValueError("Unrecognized research dataset file.")
        with path.open("rb") as stream:
            raw = stream.read(32_769)
        if len(raw) > 32_768:
            raise ValueError("Research dataset metadata is too large.")
        metadata = json.loads(raw)
        dataset = metadata["dataset"]
        details = dataset["details"]
        if (metadata["version"] != 1 or not isinstance(metadata["options"], dict)
                or not isinstance(dataset["label"], str) or not isinstance(dataset["fingerprint"], str)
                or not isinstance(details["symbol"], str)
                or not all(field in details for field in ("sessions", "first_session", "last_session",
                                                           "periods_per_year", "has_ohlc", "intraday"))):
            raise ValueError("Unrecognized research dataset metadata.")
        _instrument_details(details["symbol"], details)
        return metadata

    def catalog(self) -> dict:
        defaults = Settings()
        with self._lock:
            datasets = [item.summary() for item in self._datasets.values()]
        return {
            "datasets": datasets, "strategies": self._strategies.summaries(),
            "default_dataset_id": self._default_id, "csv_example": CSV_EXAMPLE,
            "max_upload_bytes": MAX_FILE_BYTES, "max_bars": MAX_BARS, "max_run_bars": MAX_RUN_BARS,
            "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
            "instrument_presets": [
                {"id": symbol, "label": label, **_instrument_details(symbol, {})}
                for symbol, (label, _, _) in INSTRUMENT_PRESETS.items()
            ],
            "limits": {key: dict(value) for key, value in LIMITS.items()},
            "defaults": {"initial_equity": defaults.initial_equity, "commission": defaults.commission,
                         "slippage_ticks": defaults.slippage_ticks, "holdout_percent": 30,
                         "max_contracts": defaults.max_contracts, "max_leverage": defaults.max_leverage,
                         "periods_per_year": defaults.periods_per_year, "target_vol": defaults.target_vol,
                         "vol_window": defaults.vol_window},
        }

    def import_dataset(self, request: dict) -> dict:
        item = _upload(request.get("name"), request.get("source"))
        with self._lock:
            existing = self._datasets.get(item.id)
            if existing is not None:
                return {"dataset": existing.summary()}
            if len(self._datasets) >= self._dataset_limit:
                raise ValueError(f"The workspace can store at most {MAX_DATASETS} imported datasets.")
            if self._directory is not None:
                self._save(item, request["source"])
            self._datasets[item.id] = item
        return {"dataset": item.summary()}

    @staticmethod
    def _file_options(request: dict) -> dict:
        return {key: value for key, value in request.items()
                if key in {"columns", "timezone", "timestamp_format", "aggregate_minutes", "instrument",
                           "delimiter", "decimal"}}

    def inspect(self, source: BinaryIO, request: dict) -> dict:
        return inspect_research_data(request.get("name"), source, self._file_options(request))

    def upload(self, source: BinaryIO, request: dict) -> dict:
        name = request.get("name")
        options = self._file_options(request)
        parsed = parse_research_data(name, source, options)
        economics = _instrument_details(parsed.instrument, request)
        details = _dataset_details(parsed.bars, economics, interval_seconds=parsed.interval_seconds,
                                   input_rows=parsed.input_rows, aggregate_minutes=parsed.aggregate_minutes,
                                   timezone=parsed.timezone, format=parsed.format)
        identity = json.dumps([parsed.fingerprint, economics], sort_keys=True).encode("ascii")
        key = "data-" + sha256(identity).hexdigest()
        item = Dataset(key, parsed.label, "uploaded", parsed.bars if self._directory is None else None,
                       parsed.fingerprint, details)
        with self._lock:
            if key in self._datasets:
                return {"dataset": self._datasets[key].summary()}
            if len(self._datasets) >= self._dataset_limit:
                raise ValueError(f"The workspace can store at most {MAX_DATASETS} imported datasets.")
            if self._directory is not None:
                self._save_raw(item, source, name, options)
                self._cached_bars = (key, parsed.bars)
            self._datasets[key] = item
        return {"dataset": item.summary()}

    def _save_raw(self, item: Dataset, source: BinaryIO, name: str, options: dict) -> None:
        directory = self._directory
        assert directory is not None
        directory.mkdir(parents=True, exist_ok=True)
        raw_path = directory / f"{item.id}.bars"
        manifest = directory / f"{item.id}.json"
        raw_tmp = None
        meta_tmp = None
        try:
            with NamedTemporaryFile(mode="wb", dir=directory, delete=False) as raw:
                raw_tmp = Path(raw.name)
                source.seek(0)
                copyfileobj(source, raw, length=1024 * 1024)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
                meta_tmp = Path(stream.name)
                json.dump({"version": 1, "name": name, "options": options,
                           "dataset": {"id": item.id, "label": item.label, "details": item.details,
                                       "fingerprint": item.fingerprint}}, stream, allow_nan=False)
            raw_tmp.replace(raw_path)
            meta_tmp.replace(manifest)
        finally:
            if raw_tmp is not None:
                raw_tmp.unlink(missing_ok=True)
            if meta_tmp is not None:
                meta_tmp.unlink(missing_ok=True)

    def remove(self, request: dict) -> dict:
        key = request.get("dataset_id")
        if not isinstance(key, str):
            raise ValueError("Choose an imported dataset.")
        if not self._run_lock.acquire(blocking=False):
            raise ValueError("Wait for the current backtest to finish before removing a dataset.")
        try:
            with self._lock:
                item = self._datasets.get(key)
                if item is None or item.source != "uploaded":
                    raise ValueError("Choose an imported dataset.")
                directory = self._directory
                if directory is not None:
                    (directory / f"{key}.bars").unlink(missing_ok=True)
                    (directory / f"{key}.json").unlink(missing_ok=True)
                del self._datasets[key]
                if self._cached_bars is not None and self._cached_bars[0] == key:
                    self._cached_bars = None
                if self._last_run is not None and self._last_run[1]["dataset"]["id"] == key:
                    self._last_run = None
        finally:
            self._run_lock.release()
        return {"removed": key}

    def _bars(self, item: Dataset) -> tuple[Bar, ...]:
        if item.bars is not None:
            return item.bars
        with self._lock:
            if self._cached_bars is not None and self._cached_bars[0] == item.id:
                return self._cached_bars[1]
        assert self._directory is not None
        metadata = self._raw_metadata(self._directory / f"{item.id}.json")
        path = self._directory / f"{item.id}.bars"
        if path.is_symlink() or not 1 <= path.stat().st_size <= MAX_FILE_BYTES:
            raise ValueError("The saved dataset file is invalid.")
        with path.open("rb") as source:
            parsed = parse_research_data(metadata["name"], source, metadata["options"])
        if parsed.fingerprint != item.fingerprint:
            raise ValueError("The saved data changed. Import the file again to run it.")
        with self._lock:
            if self._datasets.get(item.id) is item:
                self._cached_bars = (item.id, parsed.bars)
        return parsed.bars

    def _save(self, item: Dataset, source: str) -> None:
        directory = self._directory
        assert directory is not None
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                json.dump({"name": item.label, "source": source}, stream, ensure_ascii=False)
                stream.close()
                temporary.replace(directory / f"{item.id}.json")
            finally:
                temporary.unlink(missing_ok=True)

    def run(self, request: dict) -> dict:
        dataset_id = request.get("dataset_id", self._default_id)
        if not isinstance(dataset_id, str):
            raise ValueError("Choose a dataset from the workspace.")
        with self._lock:
            dataset = self._datasets.get(dataset_id)
        if dataset is None:
            raise ValueError("Choose a dataset from the workspace.")
        strategy, summary = self._strategies.resolve(request.get("strategy_id"))
        comparisons = request.get("benchmarks", ["long-one", "vol-long"])
        if (not isinstance(comparisons, list) or len(comparisons) > 3
                or any(not isinstance(key, str) for key in comparisons) or len(set(comparisons)) != len(comparisons)):
            raise ValueError("Choose up to three distinct comparison strategies.")
        selected = (strategy, *(self._strategies.resolve(key)[0] for key in comparisons if key != strategy.id))
        defaults = Settings()
        settings = Settings(
            initial_equity=_request_number(request, "initial_equity", defaults.initial_equity),
            commission=_request_number(request, "commission", defaults.commission),
            slippage_ticks=_request_number(request, "slippage_ticks", defaults.slippage_ticks, integer=True),
            tick_size=dataset.details["tick_size"], point_value=dataset.details["point_value"],
            max_contracts=_request_number(request, "max_contracts", defaults.max_contracts, integer=True),
            max_leverage=_request_number(request, "max_leverage", defaults.max_leverage),
            periods_per_year=_request_number(request, "periods_per_year", dataset.details["periods_per_year"]),
            target_vol=_request_number(request, "target_vol", defaults.target_vol),
            vol_window=_request_number(request, "vol_window", defaults.vol_window, integer=True),
        )
        holdout = _request_number(request, "holdout_percent", 30, integer=True)
        start = _request_date(request, "start_session")
        end = _request_date(request, "end_session")
        if start is not None and end is not None and start > end:
            raise ValueError("Start session cannot be after the end session.")
        recorded = {**asdict(settings), "holdout_percent": holdout,
                    "start_session": start.isoformat() if start else None,
                    "end_session": end.isoformat() if end else None}
        recipe = [dataset.id, [item.id for item in selected], recorded]
        run_id = sha256(json.dumps(recipe, sort_keys=True).encode("utf-8")).hexdigest()[:24]
        with self._lock:
            previous = self._last_run
            if previous is not None and previous[0] == run_id:
                return previous[1]
        if not self._run_lock.acquire(blocking=False):
            raise ValueError("A research experiment is already running.")
        try:
            bars = self._bars(dataset)
            intraday = dataset.details["intraday"]
            lower = datetime.combine(start, time.min, timezone.utc) if intraday and start else start
            upper = datetime.combine(end, time.max, timezone.utc) if intraday and end else end
            start_at = bisect_left(bars, lower, key=lambda bar: bar.session) if lower is not None else 0
            stop = bisect_right(bars, upper, key=lambda bar: bar.session) if upper is not None else len(bars)
            first = max(start_at, study_start(settings, selected))
            eligible = stop - first
            if eligible > MAX_RUN_BARS:
                raise ValueError(f"This run has {eligible:,} bars. Select up to {MAX_RUN_BARS:,} bars or import an aggregated timeframe.")
            if stop - start_at < 2:
                raise ValueError("The selected date range needs at least two bars.")
            ticks = settings.slippage_ticks
            price_floor = min((min(bar.open, bar.roll_exit_open or bar.open) for bar in bars[first:stop]), default=0)
            if price_floor and ticks * settings.tick_size >= price_floor:
                raise ValueError("Slippage per side must be less than the lowest opening price in the test.")
            scenarios = tuple(value for value in (0, ticks + 1, ticks + 3)
                              if value * settings.tick_size < price_floor)
            study = build_study(bars[:stop], settings, holdout_fraction=holdout / 100,
                                stress_ticks=scenarios, strategies=selected, start_at=start_at,
                                include_annual=False, summarize_sensitivity=True)
            windows = {"full": study.full, **{period.label.lower(): period.results for period in study.periods}}
            response = {
                "run_id": run_id,
                "dataset": dataset.summary(), "strategy": summary, "assumptions": list(ASSUMPTIONS),
                "settings": recorded,
                "windows": {key: _window(strategy.id, results, study.strategy_labels, bars,
                                         study.split if key == "holdout" else study.start,
                                         study.sensitivity_metrics[ticks] if key == "full" else None)
                            for key, results in windows.items()},
                "sensitivity": [
                    {"ticks": tick, "rows": [{"id": key, **_metric_values(metrics)} for key, metrics in runs.items()]}
                    for tick, runs in study.sensitivity_metrics.items()
                ],
            }
            with self._lock:
                self._last_run = (run_id, response, {key: results[strategy.id].fills for key, results in windows.items()})
            return response
        finally:
            self._run_lock.release()

    def export_fills(self, run_id: str, window: str) -> str:
        with self._lock:
            run = self._last_run
            if run is None or run[0] != run_id or window not in run[2]:
                raise ValueError("This run is no longer loaded. Run the experiment again to export its fills.")
            fills = run[2][window]
        output = StringIO(newline="")
        columns = ("session", "contract", "quantity", "reference_price", "fill_price", "commission", "slippage", "reason")
        writer = csv.writer(output)
        writer.writerow(columns)
        for fill in fills:
            contract = fill.contract
            if contract.lstrip()[:1] in {"=", "+", "-", "@"}:
                contract = "'" + contract
            writer.writerow((fill.session.isoformat(), contract, fill.quantity, fill.reference_price,
                             fill.fill_price, fill.commission, fill.slippage, fill.reason))
        return output.getvalue()
