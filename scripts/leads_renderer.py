#!/usr/bin/env python3
"""Render the Butterfly Signal Leads companion page from monitor state.

The page is deliberately separate from the RSI Treasure Hunt: it reports newly
observed or materially upgraded multi-check technical evidence, not an investment
ranking or recommendation.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, Iterable

BASE = Path(__file__).resolve().parent
DEFAULT_OUTPUT = BASE.parent / "leads" / "index.html"


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def label_status(row: Dict[str, Any]) -> str:
    if row.get("most_recent_qualified"):
        return "Most recent qualified"
    if row.get("fresh_primary_lead"):
        return "New primary"
    if row.get("fresh_technical_lead"):
        return "Fresh technical"
    return "Upgraded"


def evidence_tags(signals: Iterable[Any]) -> str:
    tags = [f'<span class="tag">{esc(signal)}</span>' for signal in signals if str(signal).strip()]
    return "".join(tags) or '<span class="muted">Evidence unavailable</span>'


def active_records(state: Dict[str, Any], symbol: Any) -> list[tuple[str, Dict[str, Any]]]:
    """Return currently active persisted checks for one symbol."""
    prefix = f"{str(symbol or '').strip()}|"
    return [
        (str(key), record)
        for key, record in (state.get("alerts") or {}).items()
        if isinstance(record, dict) and str(key).startswith(prefix) and record.get("active")
    ]


def latest_active_price(state: Dict[str, Any], symbol: Any) -> Any:
    """Return the newest active monitor price already persisted for a lead."""
    candidates = []
    for _, record in active_records(state, symbol):
        value = record.get("last_price")
        if isinstance(value, (int, float)) and value > 0:
            candidates.append((str(record.get("last_checked_utc") or ""), float(value)))
    return max(candidates, default=("", None))[1]


def daily_200d_context(state: Dict[str, Any], symbol: Any) -> Dict[str, Any] | None:
    """Read the monitor's persisted daily-200SMA context without new quotes."""
    record = (state.get("alerts") or {}).get(f"{str(symbol or '').strip()}|MA_STRENGTH|1d")
    if not isinstance(record, dict) or record.get("error"):
        return None
    try:
        sma = float(record["last_sma_200"])
        distance = float(record["last_ma_strength_distance_long_pct"])
    except (KeyError, TypeError, ValueError):
        return None
    state_key = str(record.get("last_ma_200_state") or "")
    # Existing persisted monitor state predates the explicit state key. It can
    # still accurately show the above/below relationship until the next scan.
    if state_key not in {"above", "rising_above", "rising_toward", "below"}:
        state_key = "above" if bool(record.get("last_ma_strength_above_long")) else "below"
    progress = str(record.get("last_ma_200_progress") or "neutral")
    if progress not in {"up", "down", "neutral"}:
        progress = "neutral"
    return {
        "state": state_key,
        "sma_200": sma,
        "distance_pct": distance,
        "progress": progress,
    }


def ma_200_tag(context: Dict[str, Any] | None) -> str:
    if not isinstance(context, dict):
        return ""
    labels = {
        "above": "Above 200D",
        "rising_above": "Rising above 200D",
        "rising_toward": "Rising toward 200D",
        "below": "Below 200D",
    }
    state = str(context.get("state") or "")
    label = labels.get(state)
    if not label:
        return ""
    try:
        sma = float(context["sma_200"])
        distance = float(context["distance_pct"])
    except (KeyError, TypeError, ValueError):
        return ""
    progress_marks = {
        "up": ("▲", "Improving relative to the daily 200D over five trading sessions"),
        "down": ("▼", "Worsening relative to the daily 200D over five trading sessions"),
    }
    progress = str(context.get("progress") or "neutral")
    marker = ""
    if progress in progress_marks:
        icon, progress_detail = progress_marks[progress]
        marker = (f'<span class="ma-200-progress ma-200-progress-{progress}" aria-label="{esc(progress_detail)}" '
                  f'title="{esc(progress_detail)}">{icon}</span>')
    tone = "above" if state in {"above", "rising_above"} else "toward" if state == "rising_toward" else "below"
    detail = f"Daily 200-day simple moving average ${sma:,.2f}; price {distance:+.2f}% from the 200D. Trend context only; not a lead qualification or rank input."
    return f'<span class="ma-200-tag ma-{tone}" aria-label="{esc(detail)}" title="{esc(detail)}">{esc(label)}{marker}</span>'


def display_name_map() -> Dict[str, str]:
    """Resolve labels from the maintained Butterfly universe without mutating it."""
    config_path = BASE / "monitor-config.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    names = dict(config.get("tickers") or {})
    for members in (config.get("categories") or {}).values():
        if isinstance(members, dict):
            names.update({str(symbol): str(name) for symbol, name in members.items()})
    return names


def active_evidence_label(key: str) -> str:
    """Turn a compact persisted alert key into a reader-facing evidence label."""
    parts = key.split("|")[1:]
    label = " · ".join(part.replace("9ema", "9EMA").replace("_", " ") for part in parts)
    return label.replace("1d", "Daily").replace("1h", "1-Hour").replace("4h", "4-Hour").replace("1w", "Weekly").replace("1m", "Monthly").replace("30m", "30-Minute")


def recent_active_leads(state: Dict[str, Any], limit: int = 3) -> list[Dict[str, Any]]:
    """Feature recent *active* qualified leads when the fresh-only feed is empty."""
    delivered = state.get("lead_delivery") if isinstance(state.get("lead_delivery"), dict) else {}
    names = display_name_map()
    candidates: list[Dict[str, Any]] = []
    for symbol, delivery in delivered.items():
        if not isinstance(delivery, dict):
            continue
        records = active_records(state, symbol)
        if not records:
            continue
        candidates.append({
            "symbol": str(symbol),
            "display_name": names.get(str(symbol), str(symbol)),
            "passed_checks": len(records),
            "fresh_confirmation_count": 0,
            "previous_checks": int(delivery.get("last_delivered_checks") or len(records)),
            "first_seen_utc": delivery.get("first_seen_utc"),
            "last_delivered_utc": delivery.get("last_delivered_utc"),
            "last_price": latest_active_price(state, symbol),
            "ma_200": daily_200d_context(state, symbol),
            "leading_signals": [active_evidence_label(key) for key, _ in records][:4],
            "active_evidence": [active_evidence_label(key) for key, _ in records],
            "most_recent_qualified": True,
        })
    candidates.sort(key=lambda row: (str(row.get("last_delivered_utc") or ""), int(row.get("passed_checks") or 0), str(row.get("symbol") or "")), reverse=True)
    return candidates[:limit]


def lead_card(row: Dict[str, Any]) -> str:
    symbol = esc(row.get("symbol"))
    name = esc(row.get("display_name"))
    checks = int(row.get("passed_checks") or 0)
    fresh = int(row.get("fresh_confirmation_count") or 0)
    status = label_status(row)
    prior_checks = row.get("previous_checks")
    first_seen = esc(row.get("first_seen_utc") or row.get("run_utc") or "This scan")
    if row.get("most_recent_qualified"):
        change = f'Qualified {first_seen} · currently active'
    else:
        change = f'+{fresh} new check{"s" if fresh != 1 else ""}' if fresh else "Freshly qualified"
        if isinstance(prior_checks, int):
            change = f'{prior_checks} → {checks} checks · {change}'
    sector = esc(str(row.get("sector") or "").replace("Butterfly List / ", ""))
    signals = row.get("leading_signals") if isinstance(row.get("leading_signals"), list) else []
    active_evidence = row.get("active_evidence") if isinstance(row.get("active_evidence"), list) else signals
    price = row.get("last_price")
    price_markup = f'<span class="lead-price">${float(price):,.2f}</span>' if isinstance(price, (int, float)) and price > 0 else ''
    ma_context = ma_200_tag(row.get("ma_200"))
    details = "".join(
        f'<li><b>{esc(label)}</b></li>'
        for label in active_evidence
    ) or "<li>Current active evidence was not retained for this scan.</li>"
    return f'''<article class="lead-card">
      <div class="lead-head"><div><h2>{name}</h2><span class="ticker">{symbol}</span>{ma_context}</div><div class="checks"><b>{checks}</b><span>checks</span>{price_markup}</div></div>
      <div class="lead-meta"><span class="status {status.lower().replace(' ', '-')}">{esc(status)}</span><span>{esc(change)}</span></div>
      <div class="tags">{evidence_tags(signals)}</div>
      <details><summary>Evidence &amp; history</summary><div class="detail-grid"><div><small>First seen</small><b>{first_seen}</b></div><div><small>Sector</small><b>{sector}</b></div></div><ul>{details}</ul></details>
    </article>'''


def render_signal_leads(state: Dict[str, Any], output: Path = DEFAULT_OUTPUT) -> Path:
    summary = state.get("last_run_summary") or {}
    if not isinstance(summary, dict):
        summary = {}
    raw_rows = summary.get("top_six") if isinstance(summary.get("top_six"), list) else []
    rows = [
        {
            **row,
            "last_price": latest_active_price(state, row.get("symbol")),
            "ma_200": daily_200d_context(state, row.get("symbol")),
        }
        for row in raw_rows if isinstance(row, dict)
    ]
    run_utc = esc(summary.get("run_utc") or "No completed scan")
    scanned = int(summary.get("scanned_symbols") or 0)
    fresh_technical = sum(bool(row.get("fresh_technical_lead")) for row in rows if isinstance(row, dict))
    upgraded = sum(not bool(row.get("fresh_technical_lead")) and not bool(row.get("fresh_primary_lead")) for row in rows if isinstance(row, dict))
    body = "".join(lead_card(row) for row in rows if isinstance(row, dict))
    if not body:
        raw_passes = int(summary.get("fresh_raw_passes") or 0)
        raw_confluence = summary.get("confluence_distribution")
        confluence: Dict[str, Any] = raw_confluence if isinstance(raw_confluence, dict) else {}
        three_plus = int(confluence.get("3+") or 0)
        recent_rows = recent_active_leads(state)
        recent_cards = "".join(lead_card(row) for row in recent_rows)
        recent_intro = (
            '<p class="empty"><b>No newly qualified or materially upgraded leads in this scan.</b> '
            f'The monitor still observed {raw_passes} fresh check passes and {three_plus} symbols with three or more active checks. '
            'The active, most recently qualified leads below are retained for context and are not new signals in this scan.</p>'
        )
        body = recent_intro + (
            f'<div class="recent-section"><h2>Most recently qualified active leads</h2>'
            f'<p class="recent-note">Active qualifying evidence retained for context — not new signals in this scan.</p>'
            f'<div class="recent-grid">{recent_cards}</div></div>'
            if recent_cards else ''
        )
    document = f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#0b1f33"><meta name="mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"><title>Butterfly Signal Leads — {run_utc}</title><link rel="icon" href="../favicon.ico" sizes="any"><link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&display=swap" rel="stylesheet"><style>
:root{{--canvas:#eef2f6;--paper:#fff;--ink:#0b1f33;--muted:#627386;--line:#dce5ec;--teal:#087368;--teal-soft:#e8f5f2;--copper:#a9632d;--copper-soft:#fff4ea}}*{{box-sizing:border-box}}body{{margin:0;background:radial-gradient(900px 450px at 8% -8%,#dcebe9,transparent 68%),var(--canvas);color:var(--ink);font:15px/1.48 Manrope,system-ui,sans-serif}}.page{{max-width:1120px;margin:auto;padding:calc(56px + env(safe-area-inset-top)) 22px 56px}}.back{{display:inline-flex;align-items:center;min-height:44px;margin-bottom:24px;padding:0 4px;color:var(--teal);font-size:.8rem;font-weight:800;text-decoration:none}}.eyebrow{{margin:0;color:var(--copper);font-size:.69rem;font-weight:800;letter-spacing:.1em;text-transform:uppercase}}h1{{margin:4px 0 7px;font-size:clamp(2rem,5vw,3.35rem);letter-spacing:-.055em;line-height:1}}.lede{{max-width:680px;margin:0;color:var(--muted)}}.snapshot{{display:inline-block;margin-top:14px;padding:6px 9px;border:1px solid var(--line);border-radius:999px;background:#fff;color:var(--muted);font-size:.72rem;font-weight:700}}.overview{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:26px 0 16px}}.stat{{padding:14px;border:1px solid var(--line);border-radius:11px;background:#fff}}.stat span{{display:block;color:var(--muted);font-size:.67rem;font-weight:800;letter-spacing:.08em;text-transform:uppercase}}.stat b{{display:block;margin-top:3px;font-size:1.45rem}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px}}.lead-card{{padding:16px;border:1px solid var(--line);border-radius:13px;background:var(--paper);box-shadow:0 8px 20px #15304a0b}}.lead-head{{display:flex;justify-content:space-between;gap:12px;align-items:start}}h2{{margin:0;font-size:1.04rem;letter-spacing:-.025em}}.ticker{{display:inline-block;margin-top:3px;color:var(--muted);font-size:.72rem;font-weight:800;letter-spacing:.05em}}.checks{{min-width:58px;text-align:right}}.checks b{{display:block;color:var(--teal);font-size:1.38rem;line-height:1}}.checks span{{color:var(--muted);font-size:.62rem;font-weight:800;letter-spacing:.06em;text-transform:uppercase}}.checks .lead-price{{display:block;margin-top:6px;color:var(--muted);font-size:.72rem;font-weight:700;letter-spacing:0;text-transform:none}}.lead-meta{{display:flex;flex-wrap:wrap;gap:7px;align-items:center;margin:12px 0 9px;color:var(--muted);font-size:.72rem;font-weight:700}}.status{{padding:3px 7px;border-radius:999px;background:var(--teal-soft);color:var(--teal);font-size:.65rem;font-weight:800}}.status.upgraded{{background:var(--copper-soft);color:var(--copper)}}.tags{{display:flex;flex-wrap:wrap;gap:5px}}.tag{{padding:3px 6px;border:1px solid #cfe9e1;border-radius:6px;background:#f5fbfa;color:#236a62;font-size:.66rem;font-weight:700}}details{{margin-top:12px;border-top:1px solid var(--line);padding-top:9px}}summary{{cursor:pointer;color:var(--teal);font-size:.72rem;font-weight:800}}.detail-grid{{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin:10px 0}}small{{display:block;color:var(--muted);font-size:.62rem;font-weight:800;letter-spacing:.06em;text-transform:uppercase}}.detail-grid b{{display:block;margin-top:2px;font-size:.72rem}}ul{{margin:8px 0 0;padding-left:18px;color:var(--muted);font-size:.72rem}}.empty{{grid-column:1/-1;margin:0;padding:22px;border:1px dashed var(--line);border-radius:12px;background:#fff;color:var(--muted)}}.recent-section{{grid-column:1/-1;margin-top:8px}}.recent-section h2{{font-size:1.18rem}}.recent-note{{margin:4px 0 12px;color:var(--muted);font-size:.76rem}}.recent-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px}}footer{{margin-top:26px;color:var(--muted);font-size:.68rem}}@media(max-width:640px){{.page{{padding:calc(40px + env(safe-area-inset-top)) 14px 36px}}.overview{{grid-template-columns:1fr 1fr}}.stat:first-child{{grid-column:1/-1}}.lead-card{{padding:14px}}}}
.ma-200-tag{{display:inline-flex;align-items:center;margin-left:6px;padding:1px 5px;border:1px solid;border-radius:999px;font-size:.60rem;font-weight:800;letter-spacing:.015em;line-height:1.35;vertical-align:middle;white-space:nowrap}}.ma-200-progress{{display:inline-block;margin-left:3px;font-size:.64rem;line-height:1}}.ma-200-progress-up{{color:#087368}}.ma-200-progress-down{{color:#a34155}}.ma-above{{color:#086357;border-color:#bfe1d8;background:#e8f5f2}}.ma-toward{{color:#875b0a;border-color:#e5bf76;background:#fff7df}}.ma-below{{color:#755061;border-color:#e8c8d0;background:#fff4f6}}</style></head><body><main class="page"><a class="back" href="../">← RSI Treasure Hunt</a><header><p class="eyebrow">Butterfly research</p><h1>Signal Leads</h1><p class="lede">Newly observed or materially upgraded multi-check technical evidence. These research signals are not investment recommendations.</p><span class="snapshot">Latest validated scan · {run_utc}</span></header><section class="overview"><div class="stat"><span>New / upgraded leads</span><b>{len(rows)}</b></div><div class="stat"><span>Fresh technical</span><b>{fresh_technical}</b></div><div class="stat"><span>Upgraded</span><b>{upgraded}</b></div></section><section class="grid" aria-label="Signal leads">{body}</section><footer>Evidence reflects the stated scan only. Signal persistence and outcome are not implied. · Version 1.0.0</footer></main><script defer src="/_vercel/insights/script.js"></script></body></html>'''
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_suffix(".html.tmp")
    tmp.write_text(document, encoding="utf-8")
    tmp.replace(output)
    return output


def render_from_state_file(state_path: Path, output: Path = DEFAULT_OUTPUT) -> Path:
    return render_signal_leads(json.loads(state_path.read_text(encoding="utf-8")), output)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, default=BASE / "state.json")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    print(render_from_state_file(args.state, args.output))
