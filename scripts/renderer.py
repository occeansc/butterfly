"""Renderer for the Butterfly Treasure Hunt research page."""
from __future__ import annotations

import html
from datetime import datetime
from typing import Any, Dict, Iterable, List
from urllib.parse import quote

from theme import display_name, shell

SHORT = {"1h": "1H", "4h": "4H"}
CONDITIONS = {
    "At target": ("at", "At reference", "at"),
    "Slightly below target": ("below", "Slightly below", "below-ref"),
    "Near target from above": ("above", "Near from above", "above-ref"),
}
MA_LABELS = {
    "above": ("Above 200D", "above"),
    "rising_above": ("Rising above 200D", "above"),
    "rising_toward": ("Rising toward 200D", "toward"),
    "below": ("Below 200D", "below"),
}


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else "n/a"), quote=True)


def number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def money(value: Any) -> str:
    n = number(value)
    return "n/a" if n is None else f"${n:,.2f}"


def signed(value: Any, suffix: str = "") -> str:
    n = number(value)
    return "n/a" if n is None else f"{'+' if n > 0 else ''}{n:.2f}{suffix}"


def tone(value: Any) -> str:
    n = number(value)
    return "dim" if not n else "pos" if n > 0 else "neg"


def day(value: Any, pattern: str = "{d} {m}") -> str:
    try:
        when = datetime.fromisoformat(str(value)[:10])
    except ValueError:
        return ""
    return pattern.format(d=when.day, m=when.strftime("%b"), y=when.year)


def rows_for_period(rows: Iterable[Dict[str, Any]], period: str) -> List[Dict[str, Any]]:
    return sorted(
        (row for row in rows if row.get("period") == period),
        key=lambda row: (float(row.get("distance", 9999)), float(row.get("rsi", 9999)), str(row.get("symbol", ""))),
    )


def earnings(row: Dict[str, Any]) -> tuple[str, str]:
    """(short tag, full description) for earnings within five days."""
    days = row.get("earnings_days_away")
    when = day(row.get("earnings_date"), "{d} {m}")
    if not isinstance(days, int) or not 0 <= days <= 5 or not when:
        return "", ""
    timing = {"BMO": ", before open", "AMC": ", after close"}.get(str(row.get("earnings_timing")), "")
    return ("Earnings today" if days == 0 else f"Earnings {days}d"), f"{when}{timing}"


def ma_200(row: Dict[str, Any]) -> Dict[str, Any]:
    context = row.get("ma_200")
    return context if isinstance(context, dict) and context.get("state") in MA_LABELS else {}


def improving(row: Dict[str, Any]) -> bool:
    context = ma_200(row)
    return context.get("state") in {"rising_above", "rising_toward"} or context.get("progress") == "up"


def ma_tag(row: Dict[str, Any]) -> str:
    context = ma_200(row)
    if not context:
        return ""
    label, css = MA_LABELS[context["state"]]
    arrow = {"up": " ▲", "down": " ▼"}.get(str(context.get("progress")), "")
    return f'<span class="tag {css}">{label}{arrow}</span>'


def fact(label: str, value: str, css: str = "") -> str:
    return f'<div><span class="label">{label}</span><b class="{css}">{value}</b></div>'


def candidate(row: Dict[str, Any], rank: str, facts: str, outlier: bool, conditions: str, note: str = "") -> str:
    symbol = str(row.get("symbol", ""))
    name = display_name(row.get("name", ""))
    key, label, css = CONDITIONS.get(str(row.get("condition")), ("neutral", "Candidate", "dim"))
    delta = number(row.get("rsi_change"))
    # Arrow only when RSI is converging on the reference.
    arrow = "<small>▲</small>" if key == "below" and delta and delta > 0 else "<small>▼</small>" if key == "above" and delta and delta < 0 else ""
    short, long = earnings(row)
    tags = ('<span class="tag outlier">Outlier</span>' if outlier else "") + ma_tag(row) + (f'<span class="tag earn">{short}</span>' if short else "")
    context = ma_200(row)
    if context:
        facts += fact("200D average", f'{money(context.get("sma_200"))} <small class="{tone(context.get("distance_pct"))}">{signed(context.get("distance_pct"), "%")}</small>')
    if long:
        facts += fact("Earnings", esc(long))
    sectors = [str(c).split(" / ")[-1] for c in row.get("categories") or [] if c != "Core Watchlist"]
    if sectors:
        facts += f'<div class="wide"><span class="label">Sector</span><b>{esc(sectors[0])}</b></div>'
    ret = row.get("return_5_bars_pct")
    return (
        f'<details class="row" data-symbol="{esc(symbol)}" data-search="{esc((symbol + " " + name).lower())}" data-condition="{conditions}" '
        f'data-earnings="{int(bool(short))}" data-improving="{int(improving(row))}"><summary>'
        f'<span class="rk">{rank}</span>'
        f'<span class="sec"><b>{esc(name)}</b><span class="meta"><span class="ticker">{esc(symbol)}</span>{tags}</span></span>'
        f'<span class="px"><b>{money(row.get("price"))}</b><i class="{tone(ret)}">{signed(ret, "%")}</i></span>'
        f'<span class="dl {tone(delta)}">{signed(delta)}</span>'
        f'<span class="rsi"><b>{arrow}{float(row.get("rsi", 0)):.2f}</b><i class="{css}">{note or label}</i></span>'
        f'<span class="cond">{float(row.get("distance", 0)):.2f}</span>'
        f'</summary><div class="detail">{facts}'
        f'<div class="wide"><a href="https://finance.yahoo.com/quote/{quote(symbol)}" target="_blank" rel="noopener">Open quote and chart ↗</a></div></div></details>'
    )


def period_row(row: Dict[str, Any], rank: int, total: int, outlier: bool) -> str:
    key, label, css = CONDITIONS.get(str(row.get("condition")), ("neutral", "Candidate", "dim"))
    facts = (
        fact("Condition", label, css)
        + fact("From 30", f'{float(row.get("distance", 0)):.2f}')
        + fact("RSI change", signed(row.get("rsi_change")), tone(row.get("rsi_change")))
        + fact("5-bar return", signed(row.get("return_5_bars_pct"), "%"), tone(row.get("return_5_bars_pct")))
        + fact("Rank", f"{rank} of {total}")
    )
    return candidate(row, str(rank), facts, outlier, key)


def section(slug: str, title: str, count: int, note: str, rows: str, column: str, more: bool) -> str:
    if not rows:
        rows = '<p class="empty">No names in the band.</p>'
    button = f'<button class="more" type="button">Show all {count}</button>' if more else ""
    return (
        f'<section class="section" id="{slug}"><div class="section-head"><h2>{esc(title)}</h2><p>{note}</p></div>'
        f'<div class="list card"><div class="thead"><span>#</span><span>Security</span><span>Price / 5-bar</span><span>Δ RSI</span>'
        f'<span>{column}</span><span>From 30</span></div>{rows}{button}</div></section>'
    )


def market_card(pulse: Dict[str, Any]) -> str:
    label = esc(pulse.get("label") or "US market")
    if not pulse.get("available"):
        return f'<div class="pulse card"><span class="label">{label}</span><p class="dim">Market data unavailable</p></div>'
    daily = number(pulse.get("daily_change_pct")) or 0.0
    distance = number(pulse.get("distance_200d_pct")) or 0.0
    month = number(pulse.get("month_change_pct")) or 0.0
    session = day(pulse.get("as_of_utc"))
    return (
        f'<div class="pulse card"><span class="label">{label}{" · " + session + " session" if session else ""}</span>'
        f'<div class="pulse-main"><strong>{float(pulse.get("close")):,.2f}</strong><em class="{tone(daily)}">{signed(daily, "%")}</em></div>'
        f'<div class="pulse-metrics"><div><span class="label">Trend</span><b class="{"pos" if distance >= 0 else "neg"}">{"Above" if distance >= 0 else "Below"} 200D</b></div>'
        f'<div><span class="label">vs 200D</span><b class="{tone(distance)}">{signed(distance, "%")}</b></div>'
        f'<div><span class="label">One month</span><b class="{tone(month)}">{signed(month, "%")}</b></div></div></div>'
    )


def render_dashboard(payload: Dict[str, Any]) -> str:
    settings = payload["settings"]
    target = float(settings["rsi"]["target"])
    low = target - float(settings["rsi"]["slightly_below_points"])
    high = target + float(settings["rsi"]["near_above_points"])
    rows = list(payload.get("rows") or [])
    periods = list(payload.get("periods") or [])
    labels = settings["period_timeframes"]
    scanned = int(payload.get("symbols_scanned") or 0)
    errors = payload.get("errors") or {}
    evaluated = max(0, scanned - len(errors))
    provisional = "provisional" in str(payload.get("research_context") or "").lower()

    seen: Dict[str, set] = {}
    for row in rows:
        seen.setdefault(str(row.get("symbol", "")), set()).add(str(row.get("period", "")))
    outliers = sorted((s for s, p in seen.items() if len(p) >= 3), key=lambda s: (-len(seen[s]), s))
    reporting = {str(r.get("symbol")) for r in rows if earnings(r)[0]}
    rising = {str(r.get("symbol")) for r in rows if improving(r)}

    sections, tabs = [], ['<button type="button" data-view="all" aria-pressed="true">All</button>']
    for period in periods:
        title = str(labels[period]["label"])
        status = str(labels[period].get("status") or "")
        if period == "4h" and provisional:
            status = "Provisional until bar close"
        scoped = rows_for_period(rows, period)
        body = "".join(period_row(r, i, len(scoped), str(r.get("symbol")) in outliers) for i, r in enumerate(scoped, 1))
        tabs.append(f'<button type="button" data-view="period-{period}" aria-pressed="false">{SHORT.get(period, title)}<b>{len(scoped)}</b></button>')
        sections.append(section(f"period-{period}", title, len(scoped), esc(status), body, "RSI", len(scoped) > 12))

    cards = []
    for index, symbol in enumerate(outliers, 1):
        found = [r for r in rows if str(r.get("symbol", "")) == symbol]
        closest = min(found, key=lambda r: float(r.get("distance", 9999)))
        frames = [p for p in periods if p in seen[symbol]]
        facts = "".join(fact(str(labels[r["period"]]["label"]), f'{float(r.get("rsi", 0)):.2f}')
                        for p in frames for r in found if r["period"] == p)
        keys = " ".join(sorted({CONDITIONS.get(str(r.get("condition")), ("neutral",))[0] for r in found}))
        note = " · ".join(SHORT.get(p, str(labels[p]["label"])[0]) for p in frames)
        cards.append(candidate(closest, str(index), facts, False, keys, note))
    tabs.append(f'<button type="button" data-view="outliers" aria-pressed="false">Outliers<b>{len(outliers)}</b></button>')
    sections.append(section("outliers", "Outliers", len(outliers), "In 3+ timeframes", "".join(cards), "Closest RSI", False))

    tabs.append(
        f'<i></i><button type="button" data-toggle="earnings" aria-pressed="false">Earnings<b>{len(reporting)}</b></button>'
        f'<button type="button" data-toggle="improving" aria-pressed="false">200D ▲<b>{len(rising)}</b></button>'
    )

    names = sorted(k for k in errors if not str(k).startswith("_"))
    issues = f"{len(errors)} data issue{'' if len(errors) == 1 else 's'}"
    issues = (f'<details class="issues"><summary>{issues}</summary><p>{esc(", ".join(names))}</p></details>'
              if names else f'<span class="label">{issues}</span>')

    as_of = str(payload.get("as_of_et") or "")
    clock = as_of[11:16]
    stamp = f'Updated <time data-asof>{day(as_of, "{d} {m} {y}")}, {clock} ET</time>' if day(as_of) else f"<time data-asof>{esc(as_of)}</time>"

    body = (
        f'<div class="market">{market_card(payload.get("market_pulse") or {})}'
        f'<div class="summary card"><div><span class="label">Candidates</span><strong>{len(rows)}</strong></div>'
        f'<a href="#outliers" data-jump="outliers"><span class="label">Outliers</span><strong>{len(outliers)}</strong></a>'
        f'<div><span class="label">Coverage</span><strong>{evaluated}/{scanned}</strong>{issues}</div></div></div>'
        '<div id="leads-preview" hidden><div class="strip-head"><b>Signal Leads</b><a href="leads/">View all →</a></div><div class="strip"></div></div>'
        '<div id="leadership-preview" hidden><div class="strip-head"><b>Leadership</b><a href="leadership/">View all →</a></div><div class="duo"></div></div>'
        '<div class="controls"><div class="filters">'
        '<input id="search" class="field" type="search" placeholder="Company or ticker" aria-label="Search company or ticker" autocomplete="off">'
        '<select id="condition" class="field" aria-label="Filter by condition"><option value="all">All conditions</option>'
        '<option value="at">At reference</option><option value="below">Slightly below</option><option value="above">Near from above</option></select></div>'
        f'<div class="tabs">{"".join(tabs)}</div><p class="matching" id="matching" role="status" hidden></p></div>'
        f'<div id="findings"><p class="label" style="margin-top:12px">RSI 14 · reference {target:.0f} · band {low:.0f} to {high:.0f}</p>'
        f'{"".join(sections)}<p class="empty" id="no-match" hidden>No matching names.</p>'
        '<p class="label" style="margin-top:14px">Source: Yahoo Finance. 200D is trend context and does not affect rank.</p></div>'
    )
    return shell(page="research", title="Butterfly Treasure Hunt", heading="Treasure Hunt", body=body, root="./", stamp=stamp)
