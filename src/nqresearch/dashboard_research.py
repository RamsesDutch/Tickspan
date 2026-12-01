"""Convert research runs to the dashboard's chart and comparison data."""

from dataclasses import asdict, fields
import csv
import json
from pathlib import Path
from typing import Any

from .data import demo_bars
from .metrics import Metrics, drawdowns, summarize
from .models import Settings
from .signals import STRATEGIES, STRATEGY_LABELS
from .study import build_study


def _series(strategy, equity, metrics, initial, *, include_baseline=True, labels=STRATEGY_LABELS):
    losses = [-loss for loss in drawdowns(equity, initial)]
    return {
        "id": strategy, "label": labels.get(strategy, strategy),
        "equity": [initial, *equity] if include_baseline else equity,
        "drawdown": [0.0, *losses] if include_baseline else losses,
        "metrics": metrics,
    }


def _metadata(synthetic, initial, dates, *, first_session):
    return {
        "title": "Synthetic NQ research" if synthetic else "User-supplied NQ research",
        "synthetic": synthetic, "initial_equity": initial, "dates": dates,
        "first_session": first_session, "last_session": dates[-1],
    }


def research_preview() -> dict:
    """Build a deterministic study when a saved research run was not provided."""
    settings = Settings()
    study = build_study(demo_bars(1500, 42), settings)
    first = next(iter(study.full.values()))
    dates = [first.baseline_session.isoformat(), *(row.session.isoformat() for row in first.rows)]
    initial = settings.initial_equity
    return {
        **_metadata(True, initial, dates, first_session=dates[1]),
        "series": [
            _series(key, [row.equity for row in result.rows],
                    asdict(summarize(result)), initial)
            for key, result in study.full.items()
        ],
        "periods": [
            {"label": period.label, "rows": _comparison(period.results)}
            for period in study.periods
        ],
        "sensitivity": [
            {"ticks": ticks, "rows": _comparison(results)}
            for ticks, results in study.sensitivity.items()
        ],
    }


def _comparison(results):
    return [{"id": key, **asdict(summarize(result))} for key, result in results.items()]


def _read_csv(path: Path):
    with path.open(encoding="utf-8", newline="") as stream:
        yield from csv.DictReader(stream)


def _metrics(row):
    numeric = {}
    for field in fields(Metrics):
        value = row[field.name]
        if field.name in {"first_session", "last_session"}:
            numeric[field.name] = value
        else:
            numeric[field.name] = float(value) if value else None
    return numeric


def research_from_run(folder: Path) -> dict[str, Any]:
    """Read comparable portfolio series and metrics from a completed CLI run."""
    try:
        metadata = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        initial = float(metadata["settings"]["initial_equity"])
        synthetic = metadata["data"]["kind"] == "synthetic"
        strategy_ids = metadata.get("strategies", STRATEGIES)
        if not strategy_ids or any(not isinstance(key, str) for key in strategy_ids):
            raise ValueError("The research run has invalid strategy IDs.")
        groups = {key: [] for key in strategy_ids}
        labels = STRATEGY_LABELS | metadata.get("strategy_labels", {})
        for row in _read_csv(folder / "equity.csv"):
            groups[row["strategy"]].append(row)

        full = {}
        periods: dict[str, list] = {}
        costs: dict[int, list] = {}
        for row in _read_csv(folder / "metrics.csv"):
            series = row["strategy"]
            info = _metrics(row)
            if row["analysis"] == "full":
                full[series] = info
            elif row["analysis"] == "period":
                periods.setdefault(row["period"], []).append({"id": series, **info})
            elif row["analysis"] == "cost":
                costs.setdefault(int(row["slippage_ticks"]), []).append({"id": series, **info})

        dates = [row["session"] for row in next(iter(groups.values()))]
        if not dates or any([row["session"] for row in group] != dates for group in groups.values()):
            raise ValueError("The research run has inconsistent trading sessions.")
        # Recent run metadata includes the previous close date. Older v1.0 runs
        # store only the first scored date, so leave the baseline date unspecified.
        baseline = metadata["evaluation"].get("baseline_session")
        chart_dates = [baseline, *dates] if baseline else dates
        result = {
            **_metadata(synthetic, initial, chart_dates, first_session=dates[0]),
            "series": [
                _series(key, [float(row["equity"]) for row in rows], full[key], initial,
                        include_baseline=bool(baseline), labels=labels)
                for key, rows in groups.items()
            ],
            "periods": [{"label": label, "rows": rows} for label, rows in periods.items()],
            "sensitivity": [{"ticks": ticks, "rows": rows} for ticks, rows in sorted(costs.items())],
        }
        json.dumps(result, allow_nan=False)
        return result
    except (KeyError, TypeError, ValueError, OSError, csv.Error):
        raise ValueError("Expected a complete research run directory with run.json, equity.csv, and metrics.csv.") from None
