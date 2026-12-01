"""Self-contained HTML reporting for an NQ research run."""

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from html import escape
from math import ceil, floor, log10
from pathlib import Path
from typing import TYPE_CHECKING

from .metrics import drawdowns, summarize
from .signals import STRATEGY_LABELS

if TYPE_CHECKING:
    from .engine import BacktestResult
    from .study import Study, StudyPeriod


PALETTE = ("#1455a5", "#a9421a", "#08786b", "#6f459f", "#8c6112", "#a53168")
STROKES = ("", "8 3", "2 3", "10 3 2 3", "5 4", "12 4")
STYLE = """
  :root { color-scheme: light; font-family: system-ui, sans-serif; color: #16212d;
    background: #edf1f6; }
  * { box-sizing: border-box; }
  body { margin: 0; }
  main { max-width: 1160px; margin: auto; padding: 36px 22px 56px; }
  header { margin-bottom: 28px; }
  h1 { margin: 0 0 10px; font-size: clamp(1.8rem, 4vw, 2.8rem); letter-spacing: -.03em; }
  h2 { margin: 0 0 14px; font-size: 1.35rem; }
  h3 { margin: 0 0 10px; font-size: 1.08rem; }
  p { margin: 0 0 12px; line-height: 1.5; }
  p:last-child { margin-bottom: 0; }
  ul { margin: 0; padding-left: 22px; line-height: 1.6; }
  section { margin-top: 24px; }
  figure, .sheet { margin: 0; padding: 18px; border: 1px solid #ced7e2; border-radius: 12px;
    background: #fff; }
  .charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(435px, 100%), 1fr));
    gap: 14px; }
  .table-wrap { overflow-x: auto; }
  table { border-collapse: collapse; width: 100%; font-size: .9rem; }
  th, td { text-align: right; white-space: nowrap; padding: 9px 12px;
    border-bottom: 1px solid #dce3eb; font-variant-numeric: tabular-nums; }
  th[scope=row], th:first-child, td:first-child { text-align: left; }
  thead th { color: #33485b; background: #f4f7fa; }
  tbody tr:last-child > * { border-bottom: none; }
  .muted { color: #465b6f; }
  summary { cursor: pointer; margin-top: 13px; color: #214974; }
  summary + .table-wrap { margin-top: 10px; }
  code { overflow-wrap: anywhere; font-size: .85em; }
  .legend { display: flex; flex-wrap: wrap; gap: 6px 16px; padding: 0; list-style: none;
    font-size: .85rem; }
  .legend li { display: inline-flex; align-items: center; gap: 5px; }
  .plot { display: block; width: 100%; height: auto; margin-bottom: 5px; overflow: visible; }
  .plot text { fill: #405468; font-family: system-ui, sans-serif; font-size: 12px; }
  .gridline { stroke: #dce4ed; stroke-width: 1; }
  .axis { stroke: #8496a8; stroke-width: 1; }
  .line { fill: none; stroke-width: 2.2; stroke-linejoin: round; vector-effect: non-scaling-stroke; }
  @media print { :root { background: #fff; } main { padding: 0; } .charts { display: block; }
    figure, .sheet { break-inside: avoid; } figure + figure { margin-top: 12px; } }
"""


def _tick_bounds(low: float, high: float) -> tuple[float, float, float]:
    if low == high:
        padding = max(abs(low) * 0.02, 0.01)
        low -= padding
        high += padding
    raw_step = (high - low) / 4
    magnitude = 10.0 ** floor(log10(raw_step))
    step = next(unit * magnitude for unit in (1, 2, 2.5, 5, 10) if unit * magnitude >= raw_step)
    return floor(low / step) * step, ceil(high / step) * step, step


def _chart(
    title: str,
    description: str,
    series: Mapping[str, Sequence[tuple[date, float]]],
    format_value: Callable[[float], str],
) -> str:
    days = [day.toordinal() for points in series.values() for day, _ in points]
    values = [value for points in series.values() for _, value in points]
    if not values:
        return f"<figure><h3>{escape(title)}</h3><p>No observations.</p></figure>"

    left, right = 86, 611
    top, bottom = 15, 225
    first = min(days)
    span = max(days) - first
    minimum, maximum, step = _tick_bounds(min(values), max(values))

    def x(day: int) -> float:
        return left + (right - left) * (day - first) / max(span, 1)

    def y(value: float) -> float:
        return bottom - (bottom - top) * (value - minimum) / (maximum - minimum)

    parts = [
        f"<figure><h3>{escape(title)}</h3>",
        '<svg class="plot" viewBox="0 0 637 257" role="img" '
        f'aria-label="{escape(description, quote=True)}">',
        f"<title>{escape(title)}</title><desc>{escape(description)}</desc>",
    ]
    for tick in range(round((maximum - minimum) / step) + 1):
        value = minimum + tick * step
        tick_y = y(value)
        label = escape(format_value(0.0 if abs(value) < step * 1e-9 else value))
        parts.extend([
            f'<line class="gridline" x1="{left}" x2="{right}" y1="{tick_y:.2f}" y2="{tick_y:.2f}"/>',
            f'<text x="{left - 9}" y="{tick_y + 4:.2f}" text-anchor="end">{label}</text>',
        ])
    parts.append(f'<path class="axis" d="M{left},{top}V{bottom}H{right}" fill="none"/>')
    offsets = sorted({round(index * span / 4) for index in range(5)})
    for offset in offsets:
        day = first + offset
        tick_x = x(day)
        label = date.fromordinal(day).isoformat()
        parts.extend([
            f'<line class="axis" x1="{tick_x:.2f}" x2="{tick_x:.2f}" y1="{bottom}" y2="{bottom + 4}"/>',
            f'<text x="{tick_x:.2f}" y="{bottom + 21}" text-anchor="middle">{label}</text>',
        ])
    legend = []
    for index, (name, points) in enumerate(series.items()):
        if not points:
            continue
        color = PALETTE[index % len(PALETTE)]
        dash = STROKES[index % len(STROKES)]
        if len(points) == 1:
            day, value = points[0]
            parts.append(f'<circle cx="{x(day.toordinal()):.2f}" cy="{y(value):.2f}" r="3" fill="{color}"/>')
        else:
            coords = " ".join(f"{x(day.toordinal()):.3f},{y(value):.3f}" for day, value in points)
            parts.append(f'<polyline class="line" points="{coords}" stroke="{color}" stroke-dasharray="{dash}"/>')
        icon = ('<svg width="24" height="10" viewBox="0 0 24 10" aria-hidden="true"><line x1="0" '
                f'x2="24" y1="5" y2="5" stroke="{color}" stroke-width="2" stroke-dasharray="{dash}"/></svg>')
        legend.append(f"<li>{icon}{escape(name)}</li>")
    parts.extend(['</svg><ul class="legend">', *legend, '</ul></figure>'])
    return "".join(parts)


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def _number(value: float | None) -> str:
    return "—" if value is None else f"{value:,.2f}"


def _usd(value: float, *, precision: int = 0) -> str:
    prefix = "−$" if value < 0 else "$"
    return f"{prefix}{abs(value):,.{precision}f}"


def _table(labels: Sequence[str], rows: Sequence[Sequence[str]], name: str) -> str:
    head = "".join(f'<th scope="col">{escape(label)}</th>' for label in labels)
    cells = []
    for main, *columns in rows:
        rest = "".join(f"<td>{escape(value)}</td>" for value in columns)
        cells.append(f'<tr><th scope="row">{escape(main)}</th>{rest}</tr>')
    body = "".join(cells)
    return (f'<div class="table-wrap" tabindex="0" role="region" aria-label="{escape(name, quote=True)}">'
            f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>')


def _full_table(results: Mapping[str, "BacktestResult"], names: Mapping[str, str]) -> str:
    rows = []
    for strategy, result in results.items():
        metrics = summarize(result)
        rows.append((
            names[strategy],
            _usd(metrics.ending_equity, precision=2),
            _percent(metrics.total_return),
            _percent(metrics.cagr),
            _percent(metrics.annual_volatility),
            _number(metrics.sharpe),
            _percent(metrics.max_drawdown),
            str(metrics.executions),
            _usd(metrics.total_costs, precision=2),
            _percent(metrics.exposed_share),
            "Insolvent" if result.insolvent else "Complete",
        ))
    labels = ("Strategy", "Ending equity", "Net return", "CAGR", "Annual vol.", "Sharpe",
              "Max drawdown", "Executions", "Costs", "Exposure", "Status")
    return _table(labels, rows, "Full-period metrics")


def _period_table(periods: Sequence["StudyPeriod"], names: Mapping[str, str]) -> str:
    rows = []
    for period in periods:
        for strategy, result in period.results.items():
            metrics = summarize(result)
            dates = f"{metrics.first_session} to {metrics.last_session}" if metrics.observations else "—"
            rows.append((period.label, names[strategy], dates, str(metrics.observations),
                         _percent(metrics.total_return), _number(metrics.sharpe), _percent(metrics.max_drawdown),
                         "Insolvent" if result.insolvent else "Complete"))
    labels = ("Period", "Strategy", "Measured sessions", "Sessions", "Net return", "Sharpe",
              "Max drawdown", "Status")
    return _table(labels, rows, "Period metrics")


def _sensitivity_table(scenarios: Mapping[int, Mapping[str, "BacktestResult"]], names: Mapping[str, str]) -> str:
    rows = []
    for ticks, results in scenarios.items():
        for strategy, result in results.items():
            metrics = summarize(result)
            rows.append((str(ticks), names[strategy], _percent(metrics.total_return),
                         _number(metrics.sharpe), _percent(metrics.max_drawdown), _usd(metrics.total_costs, precision=2),
                         "Insolvent" if result.insolvent else "Complete"))
    labels = ("Ticks per side", "Strategy", "Net return", "Sharpe", "Max drawdown", "Costs", "Status")
    return _table(labels, rows, "Slippage sensitivity metrics")


def write_report(study: "Study", path: Path, *, synthetic: bool, sha256: str) -> None:
    """Write the full report to an existing output directory."""
    equity_series = {}
    drawdown_series = {}
    names = {key: study.strategy_labels.get(key, STRATEGY_LABELS.get(key, key)) for key in study.full}
    if len(set(names.values())) != len(names):
        names = {key: f"{label} ({key})" for key, label in names.items()}
    for strategy, result in study.full.items():
        label = names[strategy]
        initial = result.settings.initial_equity
        days = [row.session for row in result.rows]
        values = [row.equity for row in result.rows]
        losses = drawdowns(values, initial)
        equity_series[label] = [(result.baseline_session, initial), *zip(days, values)]
        drawdown_series[label] = [(result.baseline_session, 0.0), *zip(days, (-loss for loss in losses))]

    sample = next(iter(study.full.values()))
    settings = sample.settings
    dates = f"{sample.rows[0].session} to {sample.rows[-1].session}" if sample.rows else "No measured sessions"
    data_label = "Synthetic demonstration data" if synthetic else "User-supplied data"
    period_groups = [period for period in study.periods if not period.label.startswith("Annual ")]
    annual_groups = [period for period in study.periods if period.label.startswith("Annual ")]
    annual = ""
    if annual_groups:
        annual = ("<details><summary>Calendar-year results</summary>"
                  f"{_period_table(annual_groups, names)}</details>")
    equity_chart = _chart("Equity (USD)", "Net account equity by session and strategy.", equity_series, _usd)
    drawdown_chart = _chart("Drawdown", "Loss from each strategy's own equity peak at each session.",
                            drawdown_series, _percent)
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<title>NQ strategy research</title><style>{STYLE}</style></head><body><main>',
        '<header><h1>NQ strategy research</h1>',
        f'<p><strong>{data_label}</strong> · {escape(dates)}</p>',
        f'<p class="muted">{_usd(settings.initial_equity, precision=2)} starting equity · '
        f'${settings.commission:,.2f} commission per contract per side · '
        f'{settings.slippage_ticks} ticks of slippage per side</p></header>',
        '<section aria-label="Equity and drawdown charts" class="charts">', equity_chart, drawdown_chart, '</section>',
        '<section class="sheet"><h2>Full-period comparison</h2>', _full_table(study.full, names), '</section>',
        '<section class="sheet"><h2>Development and holdout</h2>',
        '<p class="muted">Each slice starts with fresh equity and uses available prior history for indicators. '
        'Strategy rules are fixed across slices. The first and last calendar-year windows may be partial.</p>',
        _period_table(period_groups, names), annual, '</section>',
        '<section class="sheet"><h2>Slippage sensitivity</h2>',
        '<p class="muted">Each scenario replays the full period with the stated one-way slippage and fixed commission.</p>',
        _sensitivity_table(study.sensitivity, names), '</section>',
        '<section class="sheet"><h2>Methodology</h2><ul>',
        '<li>Daily signals use current and past bars. Orders based on the close execute at the next supplied session open. '
        'The final bar marks remaining positions to market.</li>',
        '<li>At each contract change, causal price ratios link the signal series using the outgoing and incoming opens. '
        'The simulator accounts for the two contracts separately and charges each executed roll leg.</li>',
        '<li>Annual volatility uses the sample standard deviation of equity returns and 252 sessions. '
        'Sharpe uses a zero risk-free rate. CAGR uses elapsed calendar time from the baseline close. '
        'Volatility and Sharpe are omitted when equity becomes nonpositive.</li>',
        '<li>Drawdown measures the loss from the running equity peak, including starting equity. '
        'Exposure counts sessions with a nonzero position after the open executions.</li>',
        '<li>Equity reflects futures profit and loss and modeled trading costs. Exchange margin, interest and '
        'intraday liquidation are outside the simulation. Data providers define session dates and holidays.</li>',
        f'</ul><p class="muted">Input SHA-256 <code>{escape(sha256)}</code></p></section>',
        '</main></body></html>',
    ]
    path.write_text("\n".join(parts), encoding="utf-8")
