#!/usr/bin/env python3
"""Render the Butterfly Signal Leads companion page from monitor state.

The page is deliberately separate from the RSI Treasure Hunt: it reports newly
observed or materially upgraded multi-check technical evidence, not an investment
ranking or recommendation.
"""
from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable
from urllib.parse import quote

from theme import display_name, shell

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


FRAMES = {"30m": "30-Min", "1h": "1-Hour", "4h": "4-Hour", "1d": "Daily", "1w": "Weekly", "1m": "Monthly"}


def evidence_tags(signals: Iterable[Any]) -> str:
    words = {"New RSI↑ 1m": "New monthly RSI rise", "RSI↑ 1m": "Monthly RSI rising", "9EMA 1h": "9EMA 1-Hour",
             "Vol 30m": "Volume 30-Min", "EMA cmp 30m": "EMA compression 30-Min"}
    return "".join(f'<span class="tag">{esc(words.get(str(s), s))}</span>'
                   for s in signals if str(s).strip() and s != "Fresh technical")


def grouped_evidence(items: Iterable[Any]) -> list[tuple[str, str]]:
    """Collapse "check · timeframe" entries into one line per check."""
    found: Dict[str, set] = {}
    for item in items:
        check, _, frame = str(item).partition(" · ")
        frame = frame.split("_")[0]
        if check == "EMA compression" and frame == "monthly":
            check, frame = "9EMA touch", "1m"
        found.setdefault(check, set())
        if frame in FRAMES:
            found[check].add(frame)
    order = list(FRAMES)
    return [(check, ", ".join(FRAMES[f] for f in sorted(frames, key=order.index)) or "Active")
            for check, frames in found.items()]


def day_time(value: Any) -> str:
    try:
        when = datetime.strptime(str(value), "%Y-%m-%d %H:%M UTC")
    except ValueError:
        return str(value)
    return f"{when.day} {when:%b %Y, %H:%M} UTC"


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
    labels = {"above": ("Above 200D", "above"), "rising_above": ("Rising above 200D", "above"),
              "rising_toward": ("Rising toward 200D", "toward"), "below": ("Below 200D", "below")}
    if not isinstance(context, dict) or context.get("state") not in labels:
        return ""
    label, tone = labels[context["state"]]
    arrow = {"up": " ▲", "down": " ▼"}.get(str(context.get("progress")), "")
    return f'<span class="tag {tone}">{label}{arrow}</span>'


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
    """Turn a persisted alert key into the monitor's "check · timeframe" form."""
    parts = key.split("|")[1:]
    kind = parts[0] if parts else ""
    if kind == "EMA":
        detail = parts[1] if len(parts) > 1 else ""
        if detail == "9ema_touch":
            return f"9EMA touch · {parts[2]}" if len(parts) > 2 else "9EMA touch"
        return f"EMA compression · {detail.split(':')[0]}"
    names = {"RSI": "RSI oversold", "RSI_PROGRESS": "RSI progression", "VOLUME": "Volume expansion", "MA_STRENGTH": "MA strength"}
    return names.get(kind, kind) + (f" · {parts[1]}" if len(parts) > 1 else "")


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
    symbol = str(row.get("symbol") or "")
    checks = int(row.get("passed_checks") or 0)
    fresh = int(row.get("fresh_confirmation_count") or 0)
    status = label_status(row)
    prior = row.get("previous_checks")
    first_seen = day_time(row.get("first_seen_utc") or row.get("run_utc") or "This scan")
    if row.get("most_recent_qualified"):
        change = "Currently active"
    else:
        change = f"{fresh} new this scan" if fresh else "Newly qualified"
        if isinstance(prior, int) and prior != checks:
            change += f" · previously {prior} checks"
    sector = str(row.get("sector") or "").split(" / ")[-1]
    signals = row.get("leading_signals") if isinstance(row.get("leading_signals"), list) else []
    if row.get("most_recent_qualified"):
        signals = []
    evidence = row.get("active_evidence") if isinstance(row.get("active_evidence"), list) else []
    price = row.get("last_price")
    price_markup = f'<span class="lead-price">${float(price):,.2f}</span>' if isinstance(price, (int, float)) and price > 0 else ""
    facts = "".join(f"<dt>{esc(check)}</dt><dd>{esc(frames)}</dd>" for check, frames in grouped_evidence(evidence))
    facts += f"<dt>First seen</dt><dd>{esc(first_seen)}</dd>"
    if sector:
        facts += f"<dt>Sector</dt><dd>{esc(sector)}</dd>"
    return f'''<article class="lead-card">
<div class="lead-head" id="{esc(symbol)}"><div><h2>{esc(display_name(row.get("display_name")))}</h2><span class="ticker">{esc(symbol)}</span> {ma_200_tag(row.get("ma_200"))}</div><div class="checks"><b>{checks}</b><span>checks</span>{price_markup}</div></div>
<div class="lead-meta"><span class="status {status.lower().replace(" ", "-")}">{esc(status)}</span><span>{esc(change)}</span></div>
<div class="tags">{evidence_tags(signals)}</div>
<details><summary>Evidence and history</summary><dl class="facts">{facts}</dl><a class="back" href="https://finance.yahoo.com/quote/{quote(symbol)}" target="_blank" rel="noopener">Open quote and chart ↗</a></details>
</article>'''


def render_signal_leads(state: Dict[str, Any], output: Path = DEFAULT_OUTPUT) -> Path:
    summary = state.get("last_run_summary") or {}
    if not isinstance(summary, dict):
        summary = {}
    raw_rows = summary.get("top_six") if isinstance(summary.get("top_six"), list) else []
    rows = [
        {**row, "last_price": latest_active_price(state, row.get("symbol")),
         "ma_200": daily_200d_context(state, row.get("symbol"))}
        for row in raw_rows if isinstance(row, dict)
    ]
    run_utc = str(summary.get("run_utc") or "No completed scan")
    fresh_technical = sum(bool(row.get("fresh_technical_lead")) for row in rows)
    upgraded = sum(not row.get("fresh_technical_lead") and not row.get("fresh_primary_lead") for row in rows)
    cards = "".join(lead_card(row) for row in rows)
    if not cards:
        recent = "".join(lead_card(row) for row in recent_active_leads(state))
        cards = '<p class="section-note">No new or upgraded leads in this scan.' + (
            " Most recent active leads:</p>" + recent if recent else "</p>")
    body = (
        f'<div class="stats card"><div><span class="label">Leads</span><b>{len(rows)}</b></div>'
        f'<div><span class="label">Fresh technical</span><b>{fresh_technical}</b></div>'
        f'<div><span class="label">Upgraded</span><b>{upgraded}</b></div></div>'
        f'<section class="grid" aria-label="Signal leads">{cards}</section>'
    )
    document = shell(page="leads", title=f"Butterfly Signal Leads: {esc(run_utc)}", heading="Signal Leads", body=body,
                     root="../", stamp=f'Scan <time datetime="{esc(run_utc)}">{esc(day_time(run_utc))}</time>')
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
