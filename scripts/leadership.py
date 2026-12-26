#!/usr/bin/env python3
"""Build auditable weekly/monthly Butterfly leadership reports from saved scan records.

The report ranks deduplicated eligible opportunities observed during the period.
It is deliberately not a forward-return report and does not use post-period data.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from typing import Any, Dict, Iterable, List, Tuple
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
import os
AUDIT_LOG = Path(os.environ.get("BUTTERFLY_AUDIT_PATH") or BASE / "audit.jsonl")
OUT_DIR = Path(os.environ.get("BUTTERFLY_REPORTS_DIR") or BASE / "reports")
ET = ZoneInfo("America/New_York")

# Evidence hierarchy calibrated from the July-15 no-lookahead 86-name study.
WEIGHTS = {
    "monthly_rsi_progression": 100,
    "hourly_ema_touch": 20,
    "volume_30m": 12,
    "ema_compression_30m": 8,
}


def parse_run_date(value: str) -> date:
    """Parse persisted `YYYY-MM-DD HH:MM UTC` without local-time ambiguity."""
    return datetime.strptime(value.replace(" UTC", ""), "%Y-%m-%d %H:%M").date()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", choices=("weekly", "monthly"), required=True)
    parser.add_argument(
        "--as-of",
        help="Inclusive ET report date (YYYY-MM-DD). Defaults to today in ET.",
    )
    parser.add_argument("--output", help="Optional explicit HTML output path.")
    parser.add_argument("--quiet", action="store_true", help="Write the report without stdout delivery text.")
    return parser.parse_args()


def report_window(period: str, as_of: date) -> Tuple[date, date]:
    if period == "weekly":
        return as_of.fromordinal(as_of.toordinal() - as_of.weekday()), as_of
    return as_of.replace(day=1), as_of


def read_records(start: date, end: date) -> Tuple[List[Dict[str, Any]], List[str]]:
    records: List[Dict[str, Any]] = []
    warnings: List[str] = []
    if not AUDIT_LOG.exists():
        return records, [f"Missing audit log: {AUDIT_LOG}"]
    seen_ids = set()
    with AUDIT_LOG.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                audit_id = row.get("audit_id") or f"line-{line_no}"
                if audit_id in seen_ids:
                    continue
                seen_ids.add(audit_id)
                run_date = parse_run_date(str(row["run_utc"]))
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                warnings.append(f"Skipped malformed audit record {line_no}: {exc}")
                continue
            if start <= run_date <= end:
                row["_run_date"] = run_date
                records.append(row)
    return records, warnings


def list_value(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(x) for x in value]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return list_value(parsed)
        except json.JSONDecodeError:
            return [value]
    return []


def signal_profile(row: Dict[str, Any]) -> Tuple[int, List[str]]:
    text = " ".join(
        list_value(row.get("raw_lines"))
        + list_value(row.get("scoring_lines"))
        + list_value(row.get("check_labels"))
        + list_value(row.get("signals"))
    ).casefold()
    score = 0
    labels: List[str] = []
    # The patterns accept both legacy verbose alert wording and current lean wording.
    if ("rsi" in text and "progress" in text and ("monthly" in text or "1m" in text)):
        score += WEIGHTS["monthly_rsi_progression"]
        labels.append("RSI↑ 1m")
    if ("9ema" in text and ("1-hour" in text or "1h" in text)):
        score += WEIGHTS["hourly_ema_touch"]
        labels.append("9EMA 1h")
    if ("volume" in text and ("30-minute" in text or "30m" in text)):
        score += WEIGHTS["volume_30m"]
        labels.append("Vol 30m")
    if ("200ema" in text or "200ma" in text) and ("spread" in text or "flat" in text or "compression" in text) and ("30-minute" in text or "30m" in text or "preclose" in text):
        score += WEIGHTS["ema_compression_30m"]
        labels.append("EMA cmp 30m")
    return score, labels


def excluded_real_estate(row: Dict[str, Any]) -> bool:
    haystack = " ".join([
        str(row.get("sector", "")),
        str(row.get("display_name", "")),
        " ".join(list_value(row.get("categories"))),
    ]).casefold()
    return "real estate" in haystack or "reit" in haystack


def deduplicate(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Aggregate each ticker over distinct scheduled/replayed observation times."""
    by_symbol: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    seen_observations = set()
    for row in records:
        symbol = str(row.get("symbol", "")).upper().strip()
        if not symbol or excluded_real_estate(row):
            continue
        # An audit row can appear once per rendered opportunity; preserve one symbol/run observation.
        key = (symbol, str(row.get("run_utc", "")))
        if key in seen_observations:
            continue
        seen_observations.add(key)
        by_symbol[symbol].append(row)

    leaders = []
    for symbol, observations in by_symbol.items():
        profiles = [signal_profile(row) for row in observations]
        evidence_score = sum(score for score, _ in profiles)
        check_values = [max(0, int(row.get("passed_checks") or 0)) for row in observations]
        ranks = [max(1, int(row.get("global_rank") or 999)) for row in observations]
        labels = Counter(label for _, items in profiles for label in items)
        best_row = min(observations, key=lambda row: int(row.get("global_rank") or 999))
        sector_counts = Counter(str(row.get("sector") or "Uncategorised") for row in observations)
        sector = sector_counts.most_common(1)[0][0]
        appearances = len(observations)
        average_checks = mean(check_values) if check_values else 0.0
        average_rank = mean(ranks) if ranks else 999.0
        # Period leadership rewards persistent, high-confluence eligible observations.
        # Evidence is intentionally dominant but no future return is used in this score.
        leadership_score = (
            evidence_score
            + appearances * 15
            + average_checks * 5
            + max(0.0, 10.0 - min(10.0, average_rank))
        )
        leaders.append({
            "symbol": symbol,
            "name": str(best_row.get("display_name") or symbol),
            "sector": sector,
            "appearances": appearances,
            "checks_avg": average_checks,
            "checks_max": max(check_values) if check_values else 0,
            "best_rank": min(ranks) if ranks else None,
            "score": leadership_score,
            "leading_signals": [label for label, _ in labels.most_common()],
            "first_seen": min(str(row["run_utc"]) for row in observations),
            "last_seen": max(str(row["run_utc"]) for row in observations),
        })
    return sorted(leaders, key=lambda row: (-row["score"], -row["appearances"], -row["checks_avg"], row["symbol"]))


def esc(value: Any) -> str:
    return html.escape(str(value))


def signal_badges(signals: List[str]) -> str:
    if not signals:
        return '<span class="muted">Confluence-led</span>'
    return "".join(f'<span class="badge">{esc(label)}</span>' for label in signals[:4])


def sector_rows(leaders: List[Dict[str, Any]]) -> List[Tuple[str, int, float, List[str]]]:
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in leaders:
        grouped[row["sector"]].append(row)
    rows = []
    for sector, members in grouped.items():
        rows.append((sector, len(members), sum(float(x["score"]) for x in members), [x["symbol"] for x in members[:5]]))
    return sorted(rows, key=lambda row: (-row[2], -row[1], row[0]))


def comparison_window(period: str, start: date) -> Tuple[date, date]:
    """Return the immediately preceding comparable calendar window."""
    if period == "weekly":
        prior_end = start - timedelta(days=1)
        return prior_end - timedelta(days=6), prior_end
    prior_end = start - timedelta(days=1)
    return prior_end.replace(day=1), prior_end


def monthly_rsi_observations(records: Iterable[Dict[str, Any]]) -> int:
    return sum(1 for row in records if "RSI↑ 1m" in signal_profile(row)[1])


def relative_rsi_summary(records: Iterable[Dict[str, Any]], benchmark: str) -> Tuple[int, int, float]:
    """Return recorded relative-RSI sample count, pass count, and mean spread."""
    spreads: List[float] = []
    passes = 0
    for row in records:
        for observation in list_value(row.get("relative_rsi_observations")):
            if not isinstance(observation, dict):
                continue
            comparisons = observation.get("comparisons")
            comparison = comparisons.get(benchmark) if isinstance(comparisons, dict) else None
            if not isinstance(comparison, dict):
                continue
            try:
                spread = float(comparison.get("spread"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(spread):
                continue
            spreads.append(spread)
            passes += int(bool(comparison.get("pass")))
    return len(spreads), passes, mean(spreads) if spreads else 0.0


def normalize_sector_scores(rows: List[Tuple[str, int, float, List[str]]], scan_count: int) -> List[Tuple[str, int, float, List[str]]]:
    """Make cross-window sector-score comparisons robust to differing scan counts."""
    divisor = max(1, scan_count)
    return [(sector, count, score / divisor, symbols) for sector, count, score, symbols in rows]


def format_sector_moves(current: List[Tuple[str, int, float, List[str]]], prior: List[Tuple[str, int, float, List[str]]], direction: str) -> str:
    prior_scores = {sector: score for sector, _, score, _ in prior}
    moves = []
    for sector, count, score, symbols in current:
        change = score - prior_scores.get(sector, 0.0)
        if (direction == "up" and change > 0) or (direction == "down" and change < 0):
            moves.append((abs(change), sector, count, score, change, symbols))
    if not moves:
        return "No material comparable-sector change was observed."
    moves.sort(reverse=True)
    parts = []
    for _, sector, count, score, change, symbols in moves[:3]:
        verb = "up" if change > 0 else "down"
        parts.append(f"<strong>{esc(sector)}</strong> {verb} {abs(change):.0f} normalized score points per observed scan ({count} names; {esc(', '.join(symbols[:3]))})")
    return "; ".join(parts) + "."


def render_html(period: str, start: date, end: date, records: List[Dict[str, Any]], leaders: List[Dict[str, Any]], warnings: List[str]) -> str:
    cap = 30 if period == "weekly" else 120
    display = leaders[:cap]
    title_period = "Weekly" if period == "weekly" else "Monthly"
    scan_times = sorted({str(row.get("run_utc")) for row in records})
    source_dates = sorted({str(row["_run_date"]) for row in records})
    sectors = sector_rows(leaders)
    comparison_start, comparison_end = comparison_window(period, start)
    comparison_records, comparison_warnings = read_records(comparison_start, comparison_end)
    comparison_leaders = deduplicate(comparison_records)
    comparison_scan_times = sorted({str(row.get("run_utc")) for row in comparison_records})
    comparison_sectors = sector_rows(comparison_leaders)
    normalized_sectors = normalize_sector_scores(sectors, len(scan_times))
    normalized_comparison_sectors = normalize_sector_scores(comparison_sectors, len(comparison_scan_times))
    comparison_ready = len(scan_times) >= 3 and len(comparison_scan_times) >= 3
    current_total_score = sum(score for _, _, score, _ in sectors)
    top_three_score = sum(score for _, _, score, _ in sectors[:3])
    concentration = (top_three_score / current_total_score * 100.0) if current_total_score else 0.0
    primary_count = monthly_rsi_observations(records)
    prior_primary_count = monthly_rsi_observations(comparison_records)
    primary_rate = (primary_count / len(records) * 100.0) if records else 0.0
    prior_primary_rate = (prior_primary_count / len(comparison_records) * 100.0) if comparison_records else 0.0
    spy_relative_samples, spy_relative_passes, spy_relative_mean = relative_rsi_summary(records, "SPY")
    mags_relative_samples, mags_relative_passes, mags_relative_mean = relative_rsi_summary(records, "MAGS")
    generated = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    top = display[0] if display else None
    coverage = "No eligible audit observations were available."
    if source_dates:
        coverage = f"{source_dates[0]} to {source_dates[-1]} ({len(source_dates)} observation dates)."
    table_rows = "".join(
        f"<tr><td class='rank'>{idx}</td><td><strong>${esc(row['symbol'])}</strong><br><span class='company'>{esc(row['name'])}</span></td>"
        f"<td>{esc(row['sector'])}</td><td>{row['appearances']}</td><td>{row['checks_avg']:.1f} / {row['checks_max']}</td>"
        f"<td>{signal_badges(row['leading_signals'])}</td><td>{row['best_rank']}</td></tr>"
        for idx, row in enumerate(display, 1)
    ) or "<tr><td colspan='7' class='muted'>No eligible non-REIT opportunities in this reporting window.</td></tr>"
    sector_html = "".join(
        f"<div class='sector-card'><div class='sector-name'>{esc(sector)}</div><div class='sector-score'>{score:.0f}</div>"
        f"<div class='sector-note'>{count} leadership names · {esc(', '.join(symbols))}</div></div>"
        for sector, count, score, symbols in sectors[:12]
    ) or "<p class='muted'>No sector leadership data available.</p>"
    caveat = ""
    replay_records = [row for row in records if row.get("record_origin") == "historical_replay"]
    replay_dates = sorted({str(row["_run_date"]) for row in replay_records})
    replay_note = ""
    if replay_dates:
        replay_note = (
            "<div class='notice'><strong>Historical reconstruction.</strong> "
            f"This window includes {len(replay_records):,} eligible observations from {len(replay_dates)} post-close historical replays "
            f"({replay_dates[0]} to {replay_dates[-1]}). Each replay used the production monitor in an isolated state with Yahoo end-bounded data and a hard bar cutoff; no future bars were used.</div>"
        )
    if source_dates and source_dates[0] > start.isoformat():
        caveat = f"<div class='notice warn'><strong>Coverage note.</strong> The requested window begins {start.isoformat()}, but archived audit observations begin {source_dates[0]}. The report ranks the available recorded observations only; it does not invent missing runs.</div>"
    warning_html = ""
    if warnings:
        warning_html = f"<div class='notice warn'><strong>Data hygiene:</strong> {esc(warnings[0])}</div>"
    insights_html = ""
    if spy_relative_samples or mags_relative_samples:
        relative_strength_html = (
            f"<strong>RSI vs SPY:</strong> {spy_relative_passes}/{spy_relative_samples} recorded comparisons were above SPY; mean RSI spread {spy_relative_mean:+.1f}. "
            f"<strong>RSI vs MAGS:</strong> {mags_relative_passes}/{mags_relative_samples} were above MAGS; mean spread {mags_relative_mean:+.1f}. "
            "This distinguishes broad-market relative strength from strength versus mega-cap growth leadership."
        )
    else:
        relative_strength_html = "Structured SPY/MAGS relative-RSI capture begins with new scans; this historical window has no comparable archived samples, so no relative-strength conclusion is stated."
    if comparison_ready:
        top_sector = sectors[0] if sectors else None
        leadership_summary = (
            f"<strong>{esc(top_sector[0])}</strong> is the highest-ranked sector by Butterfly leadership score "
            f"({top_sector[2]:.0f}; {top_sector[1]} eligible names). The top three sectors account for {concentration:.0f}% of the report's aggregate leadership score."
            if top_sector else "No eligible sector leadership was observed in this window."
        )
        insights_html = (
            "<section class='card insight-card'><h2>Period intelligence: what strengthened, faded, and merits attention</h2>"
            "<p class='method'>These are evidence-weighted technical-leadership observations, not proof of investor capital flows. They are intended to generate better research questions about where relative strength is improving or deteriorating.</p>"
            f"<div class='insight-grid'><div class='insight'><h3>Leadership concentration</h3><p>{leadership_summary}</p></div>"
            f"<div class='insight'><h3>Strengthening versus {comparison_start}–{comparison_end}</h3><p>{format_sector_moves(normalized_sectors, normalized_comparison_sectors, 'up')}</p></div>"
            f"<div class='insight'><h3>Fading versus {comparison_start}–{comparison_end}</h3><p>{format_sector_moves(normalized_sectors, normalized_comparison_sectors, 'down')}</p></div>"
            f"<div class='insight'><h3>Quality of leadership</h3><p><strong>{primary_count:,} of {len(records):,}</strong> eligible observations ({primary_rate:.1f}%) carried the primary 1m RSI progression signal, versus {prior_primary_count:,} of {len(comparison_records):,} ({prior_primary_rate:.1f}%) in the prior window. Treat a rise as broader primary-evidence participation, not a return forecast.</p></div>"
            f"<div class='insight'><h3>Relative-strength regime</h3><p>{relative_strength_html}</p></div></div></section>"
        )
    else:
        insights_html = (
            "<section class='card insight-card'><h2>Period intelligence</h2><p class='method'>Comparable rotation analysis is withheld because the current/prior windows have only "
            f"{len(scan_times)}/{len(comparison_scan_times)} archived scans (minimum: 3 each) for {start}–{end} versus {comparison_start}–{comparison_end}. "
            "This discipline prevents the report from inferring rotation from uneven coverage.</p>"
            f"<div class='insight-grid'><div class='insight'><h3>Relative-strength regime</h3><p>{relative_strength_html}</p></div></div></section>"
        )
    return f"""<!doctype html>
<html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1,viewport-fit=cover'><meta name='theme-color' content='#0b1f33'><meta name='mobile-web-app-capable' content='yes'><meta name='apple-mobile-web-app-capable' content='yes'><meta name='apple-mobile-web-app-status-bar-style' content='black-translucent'>
<title>Butterfly {title_period} Leadership Report · {start} to {end}</title>
<style>
:root{{--navy:#101b31;--blue:#3b82f6;--teal:#20b7a5;--gold:#f5b942;--ink:#18263c;--muted:#66758b;--line:#e4eaf2;--paper:#fff;--wash:#f4f7fb;--soft:#edf4ff}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--wash);color:var(--ink);font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}}header{{background:radial-gradient(circle at 88% 5%,#2c5fa3 0,transparent 32%),linear-gradient(130deg,#0b1528,#193764 60%,#155c78);color:#fff;padding:calc(58px + env(safe-area-inset-top)) max(24px,calc((100vw - 1200px)/2)) 76px}}.eyebrow{{text-transform:uppercase;letter-spacing:.16em;font-size:11px;font-weight:800;opacity:.76}}h1{{font-size:clamp(34px,5vw,58px);line-height:1.03;margin:12px 0 14px;max-width:820px}}.subtitle{{font-size:18px;max-width:780px;opacity:.9;margin:0}}main{{max-width:1200px;margin:-38px auto 0;padding:0 22px 72px}}.panel,.card{{background:var(--paper);border:1px solid var(--line);box-shadow:0 14px 36px rgba(18,43,77,.08);border-radius:18px}}.panel{{padding:22px 24px}}.metrics{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin:22px 0 30px}}.metric{{padding:18px;border-radius:15px;background:linear-gradient(140deg,#fff,#f6f9ff);border:1px solid var(--line)}}.metric .label{{color:var(--muted);font-size:11px;font-weight:800;letter-spacing:.09em;text-transform:uppercase}}.metric .value{{font-size:30px;font-weight:850;margin:3px 0}}.metric .note{{color:var(--muted);font-size:12px}}section{{margin-top:28px}}h2{{font-size:25px;margin:0 0 13px}}.method{{color:var(--muted);margin:0;max-width:920px}}.notice{{padding:14px 16px;border-radius:12px;margin:18px 0;background:#eaf5ff;border-left:4px solid var(--blue)}}.notice.warn{{background:#fff8e9;border-left-color:var(--gold)}}.sector-grid{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}}.sector-card{{background:var(--paper);border:1px solid var(--line);padding:16px;border-radius:14px}}.sector-name{{font-weight:800}}.sector-score{{font-size:26px;font-weight:850;color:#1765ba;margin-top:5px}}.sector-note{{font-size:12px;color:var(--muted)}}.insight-card{{padding:22px}}.insight-grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}}.insight{{background:var(--soft);border:1px solid #d8e7fb;border-radius:14px;padding:16px}}.insight h3{{font-size:14px;margin:0 0 7px}}.insight p{{margin:0;color:var(--ink)}}.table-wrap{{overflow:auto}}table{{border-collapse:collapse;width:100%;min-width:820px}}th{{background:#eff5fd;color:#40516a;text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.08em;padding:12px 10px;border-bottom:1px solid var(--line)}}td{{padding:13px 10px;border-bottom:1px solid #edf1f6;vertical-align:top}}tr:hover td{{background:#fafcff}}.rank{{font-weight:850;color:#2169bc;width:42px}}.company,.muted{{color:var(--muted);font-size:12px}}.badge{{display:inline-block;background:#e6f8f4;color:#087a6a;padding:3px 7px;border-radius:999px;font-size:11px;font-weight:750;margin:0 4px 4px 0}}footer{{margin-top:36px;color:var(--muted);font-size:12px}}@media(max-width:800px){{header{{padding:calc(42px + env(safe-area-inset-top)) 24px 65px}}main{{padding:0 14px 50px}}.metrics,.sector-grid{{grid-template-columns:repeat(2,minmax(0,1fr))}}.panel{{padding:18px}}}}@media print{{body{{background:#fff}}header{{padding:32px}}main{{margin:0;max-width:none}}.panel,.card{{box-shadow:none}}section{{break-inside:avoid}}}}
</style></head><body>
<header><div class='eyebrow'>Butterfly · evidence-weighted market intelligence</div><h1>{title_period} Leadership Report</h1><p class='subtitle'>{esc(start.isoformat())} to {esc(end.isoformat())} · Deduplicated eligible opportunities, ranked by recurring evidence rather than raw alert volume.</p></header>
<main><div class='panel'><div class='eyebrow' style='color:#47617f'>Executive view</div><div class='metrics'>
<div class='metric'><div class='label'>Leadership names</div><div class='value'>{len(display)}</div><div class='note'>of {len(leaders)} eligible non-REIT tickers</div></div>
<div class='metric'><div class='label'>Observed scans</div><div class='value'>{len(scan_times)}</div><div class='note'>{coverage}</div></div>
<div class='metric'><div class='label'>Eligible observations</div><div class='value'>{len(records):,}</div><div class='note'>before ticker deduplication</div></div>
<div class='metric'><div class='label'>Top leader</div><div class='value'>{('$' + top['symbol']) if top else 'n/a'}</div><div class='note'>{esc(top['name']) if top else 'No eligible names'}</div></div>
</div>
<p class='method'><strong>What this is:</strong> a leadership map of symbols that repeatedly met Butterfly’s qualifying confluence during the period. <strong>What this is not:</strong> a return forecast or a statement of capital flows.</p>{replay_note}{caveat}{warning_html}</div>
<section><h2>Leadership by sector</h2><div class='sector-grid'>{sector_html}</div></section>
{insights_html}
<section class='card' style='padding:22px'><h2>Ranked leadership list</h2><p class='method'><strong>Primary leading evidence: monthly RSI progression (1m).</strong> A 1h 9EMA touch, 30m volume expansion, and 30m EMA compression are secondary confirmations, not leading evidence. Persistence and average non-context confluence provide supporting weight; Top-50 liquidity remains a live-monitor tie-breaker. Real Estate / REIT names are excluded.</p><div class='table-wrap'><table><thead><tr><th>#</th><th>Name</th><th>Sector</th><th>Appearances</th><th>Checks avg / max</th><th>Evidence observed</th><th>Best scan rank</th></tr></thead><tbody>{table_rows}</tbody></table></div></section>
<section class='card' style='padding:22px'><h2>Methodology & provenance</h2><ul><li>Input: eligible Butterfly observations recorded inside the reporting window.</li><li>Deduplication: at most one observation per ticker per recorded run; each ticker is shown once in the final ranking.</li><li>Scoring uses only information available at each observation. No post-period prices, forward returns, or lookahead data enter this leadership rank.</li><li>Monthly RSI progression is a higher-priority signal based on the July-15 no-lookahead replay; the weighting is provisional and will be revalidated against future audit outcomes.</li><li>Maximum display: {cap} names for this {period} report.</li></ul></section>
<footer>Generated {generated}. Not investment advice. Version 1.1.0</footer></main><script defer src="/_vercel/insights/script.js"></script></body></html>"""


def main() -> int:
    args = parse_args()
    as_of = date.fromisoformat(args.as_of) if args.as_of else datetime.now(ET).date()
    start, end = report_window(args.period, as_of)
    records, warnings = read_records(start, end)
    leaders = deduplicate(records)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    default_name = f"Butterfly_{args.period.title()}_Leadership_{start.isoformat()}_to_{end.isoformat()}.html"
    output = Path(args.output) if args.output else OUT_DIR / default_name
    output.write_text(render_html(args.period, start, end, records, leaders, warnings), encoding="utf-8")
    if not args.quiet:
        print(f"🦋 Butterfly {args.period} leadership report: {start.isoformat()} to {end.isoformat()} · {min(len(leaders), 30 if args.period == 'weekly' else 120)} names")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
