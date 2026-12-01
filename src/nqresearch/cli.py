"""Command-line entry points for local, reproducible research runs."""

import argparse
from collections.abc import Iterable
import csv
from dataclasses import asdict, fields
from hashlib import file_digest
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import __version__
from .data import demo_bars, load_bars, prepare_bars, write_bars
from .engine import EquityRow, Fill
from .metrics import Metrics, summarize
from .models import POINT_VALUE, TICK_SIZE, Settings
from .report import write_report
from .signals import BUILTIN_STRATEGIES
from .strategy_library import read_definition
from .study import Study, build_study, study_start
from .trading import MAX_DASHBOARD_CONTRACTS


def _research_options(parser: argparse.ArgumentParser) -> None:
    defaults = asdict(Settings())
    for name, default in defaults.items():
        parser.add_argument(f"--{name.replace('_', '-')}", type=type(default), default=default)
    parser.add_argument("--holdout-fraction", type=float, default=0.30)
    parser.add_argument("--stress-ticks", type=int, nargs="+", default=(0, 2, 4),
                        metavar="TICKS")
    parser.add_argument("--strategy-file", type=Path, help="add a JSON or .pine strategy to the built-in comparison")
    parser.add_argument("--out", type=Path, required=True, help="new results directory")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nqresearch",
        description="Tickspan futures dashboard and systematic strategy research tools.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="generate synthetic sessions and run a study")
    demo.add_argument("--sessions", type=int, default=2400)
    demo.add_argument("--seed", type=int, default=42)
    _research_options(demo)

    run = commands.add_parser("run", help="run a study using your daily NQ contract CSV")
    run.add_argument("--input", type=Path, required=True)
    _research_options(run)

    prepare = commands.add_parser("prepare", help="join raw contract prices and a roll schedule")
    prepare.add_argument("--contracts", type=Path, required=True)
    prepare.add_argument("--schedule", type=Path, required=True)
    prepare.add_argument("--out", type=Path, required=True, help="new active-contract CSV path")
    dashboard = commands.add_parser("dashboard", help="start the local research and trading dashboard")
    dashboard.add_argument("--port", type=int, default=8765, help="loopback port (default 8765)")
    dashboard.add_argument("--open", action="store_true", help="open the dashboard in your browser")
    dashboard.add_argument("--research-dir", type=Path, help="output directory of an existing research run")
    dashboard.add_argument("--research-data-dir", type=Path, default=Path.home() / ".nqresearch" / "research-data",
                           help="local directory for uploaded Research Studio datasets")
    dashboard.add_argument("--strategy-data", type=Path, help="daily NQ CSV for Strategy Library comparisons")
    dashboard.add_argument("--strategy-dir", type=Path, default=Path.home() / ".nqresearch" / "strategies",
                           help="local directory for imported strategy JSON files")
    dashboard.add_argument("--indicator-dir", type=Path, default=Path.home() / ".nqresearch" / "indicators",
                           help="local directory for imported Pine indicator scripts")
    dashboard.add_argument("--max-contracts", type=int, default=MAX_DASHBOARD_CONTRACTS,
                           help=f"initial dashboard order and position limit (default {MAX_DASHBOARD_CONTRACTS})")
    dashboard.add_argument("--allow-broker-orders", action="store_true",
                           help="permit in-app broker authorization after startup")
    dashboard.add_argument("--order-journal", type=Path, default=Path.home() / ".nqresearch" / "orders.jsonl",
                           help="local broker order journal and base path for saved chart exits")
    dashboard.add_argument("--journal-db", type=Path, default=Path.home() / ".nqresearch" / "trade-journal.sqlite3",
                           help="local trade journal database for TopstepX fills and trade notes")
    dashboard.add_argument("--shadow-db", type=Path, default=Path.home() / ".nqresearch" / "shadow.sqlite3",
                           help="local Shadow sessions and simulated trades database")
    dashboard.add_argument("--reconciled-order", action="append", default=[], metavar="REQUEST_ID",
                           help="acknowledge a dispatch checked directly in the broker")
    return parser


def _write_csv(path: Path, headers: list[str], rows: Iterable[dict]) -> None:
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _write_outputs(study: Study, path: Path, *, synthetic: bool, sha256: str) -> None:
    groups = [("full", "Full", study.full)]
    groups.extend(("period", period.label, period.results) for period in study.periods)
    groups.extend(("cost", f"{ticks} ticks", results) for ticks, results in study.sensitivity.items())
    _write_csv(
        path / "metrics.csv",
        ["analysis", "period", "strategy", "slippage_ticks", "insolvent",
         *(field.name for field in fields(Metrics))],
        (
            dict(analysis=analysis, period=label, strategy=strategy,
                 slippage_ticks=result.settings.slippage_ticks, insolvent=result.insolvent,
                 **asdict(summarize(result)))
            for analysis, label, results in groups
            for strategy, result in results.items()
        ),
    )
    _write_csv(
        path / "equity.csv", ["strategy", *(field.name for field in fields(EquityRow))],
        (dict(strategy=strategy, **asdict(row))
         for strategy, result in study.full.items() for row in result.rows),
    )
    _write_csv(
        path / "fills.csv", ["strategy", *(field.name for field in fields(Fill))],
        (dict(strategy=strategy, **asdict(fill))
         for strategy, result in study.full.items() for fill in result.fills),
    )
    write_report(study, path / "report.html", synthetic=synthetic, sha256=sha256)


def _run(args: argparse.Namespace) -> None:
    settings = Settings(**{field.name: getattr(args, field.name) for field in fields(Settings)})
    destination = args.out.resolve()
    if destination.exists():
        raise ValueError(f"output directory already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    synthetic = args.command == "demo"
    imported = read_definition(args.strategy_file) if args.strategy_file is not None else None
    strategies = (*BUILTIN_STRATEGIES, imported.strategy) if imported else BUILTIN_STRATEGIES
    minimum = study_start(settings, strategies) + 2

    with TemporaryDirectory(prefix=".nqresearch-", dir=destination.parent) as staging:
        stage = Path(staging) / "results"
        stage.mkdir()
        if synthetic:
            if not minimum <= args.sessions <= 50_000:
                raise ValueError(f"demo sessions must be between {minimum} and 50,000")
            input_path = stage / "demo_bars.csv"
            write_bars(input_path, demo_bars(args.sessions, args.seed))
        else:
            input_path = args.input
        sha256 = _digest(input_path)
        bars = load_bars(input_path)
        if not synthetic and _digest(input_path) != sha256:
            raise ValueError("input CSV changed while it was being read")
        study = build_study(
            bars, settings, holdout_fraction=args.holdout_fraction,
            stress_ticks=tuple(args.stress_ticks), strategies=strategies,
        )
        _write_outputs(study, stage, synthetic=synthetic, sha256=sha256)

        metadata = {
            "version": __version__,
            "data": {
                "kind": "synthetic" if synthetic else "user-supplied",
                "file": input_path.name,
                "sha256": sha256,
                "sessions": len(bars),
                "first_session": bars[0].session.isoformat(),
                "last_session": bars[-1].session.isoformat(),
            },
            "contract": {"root": "NQ", "point_value_usd": POINT_VALUE, "tick_size": TICK_SIZE},
            "settings": asdict(settings),
            "strategies": list(study.full),
            "strategy_labels": study.strategy_labels,
            "evaluation": {
                "first_scored_session": bars[study.start].session.isoformat(),
                "baseline_session": bars[study.start - 1].session.isoformat(),
                "first_holdout_session": bars[study.split].session.isoformat(),
                "holdout_fraction": args.holdout_fraction,
                "slippage_ticks_per_side": list(study.sensitivity),
            },
        }
        if synthetic:
            metadata["data"]["seed"] = args.seed
        if imported:
            metadata["imported_strategy"] = {
                "definition": json.loads(imported.normalized), "sha256": imported.digest,
                "format": "pine" if imported.pine_source is not None else "json",
            }
        (stage / "run.json").write_text(
            json.dumps(metadata, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        stage.rename(destination)
    print(f"Report saved to {destination / 'report.html'}")


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "dashboard":
            from .dashboard import serve_dashboard
            serve_dashboard(args)
        elif args.command == "prepare":
            bars = prepare_bars(args.contracts, args.schedule)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            write_bars(args.out, bars)
            print(f"Wrote {len(bars)} sessions to {args.out}")
        else:
            _run(args)
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(2, f"nqresearch: {exc}\n")
    return 0
