#!/usr/bin/env python3
"""Premium, responsive renderer for the hosted Butterfly Treasure Hunt dashboard."""
from __future__ import annotations

import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List


LIVE_REFRESH_SCRIPT = '''<script>
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => navigator.serviceWorker.register('./service-worker.js', { scope: './', updateViaCache: 'none' }).then(reg => reg.update()).catch(() => {}));
}
(() => {
  let wasHidden = false;
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { wasHidden = true; return; }
    if (wasHidden) location.reload();
  });
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
})();
</script>'''


SIGNAL_LEADS_EMBED_SCRIPT = '''<script>
(() => {
  const escapeHtml = value => String(value).replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const addOutlierPrices = () => {
    document.querySelectorAll('.outlier-card').forEach(card => {
      if (card.querySelector('.outlier-price')) return;
      const ticker = card.querySelector('.ticker')?.textContent?.trim();
      const sourceRow = [...document.querySelectorAll('.candidate-row')].find(row => row.querySelector('.ticker')?.textContent?.trim() === ticker);
      const price = sourceRow?.querySelector('td:last-child strong')?.textContent?.trim();
      if (!price) return;
      const priceBox = document.createElement('div');
      priceBox.className = 'outlier-price';
      priceBox.innerHTML = `<strong>${escapeHtml(price)}</strong>`;
      card.querySelector('.outlier-identity')?.append(priceBox);
    });
  };
  const mount = () => {
    addOutlierPrices();
    const overview = document.querySelector('.overview');
    if (!overview || document.getElementById('signal-leads-preview')) return;
    fetch('leads/', {cache: 'no-store'})
      .then(response => response.ok ? response.text() : Promise.reject())
      .then(source => {
        const leadDocument = new DOMParser().parseFromString(source, 'text/html');
        const sourceCards = [...leadDocument.querySelectorAll('.lead-card')].slice(0, 12);
        if (!sourceCards.length) return;
        const section = document.createElement('section');
        section.id = 'signal-leads-preview';
        section.className = 'signal-leads-preview';
        const cards = sourceCards.map(card => {
          const name = card.querySelector('h2')?.textContent?.trim() || '—';
          const ticker = card.querySelector('.ticker')?.textContent?.trim() || '—';
          const checkCount = card.querySelector('.checks b')?.textContent?.trim() || '—';
          const price = card.querySelector('.lead-price')?.textContent?.trim() || '';
          const meta = [...card.querySelectorAll('.lead-meta span')].map(node => node.textContent.trim()).filter(Boolean).join(' · ');
          const evidence = [...card.querySelectorAll('.tags span')].slice(0, 3).map(node => node.textContent.trim()).filter(Boolean).join(' · ');
          return `<a class="signal-lead-preview" href="leads/" aria-label="View ${escapeHtml(ticker)} in Signal Leads"><div><strong>${escapeHtml(ticker)}</strong><span>${escapeHtml(name)}</span></div><div class="signal-lead-preview-metrics"><b>${escapeHtml(checkCount)} checks</b>${price ? `<span>${escapeHtml(price)}</span>` : ''}</div><small>${escapeHtml(meta || evidence)}</small></a>`;
        }).join('');
        section.innerHTML = `<div class="signal-leads-heading"><div><p class="eyebrow">Separate research feed</p><h2>Signal Leads</h2><p>New or materially upgraded multi-check evidence. Not comparable to RSI candidates.</p></div><a href="leads/">Open full evidence <span aria-hidden="true">→</span></a></div><div class="signal-leads-grid">${cards}</div>`;
        overview.insertAdjacentElement('afterend', section);
      })
      .catch(() => {});
  };
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', mount) : mount();
})();
</script><style>
.signal-leads-preview{margin:12px 0 22px;padding:18px;border:1px solid #bfe1d8;border-radius:12px;background:linear-gradient(135deg,#f6fcfa,#eef8f5)}
.signal-leads-heading{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;margin-bottom:13px}.signal-leads-heading h2{margin-bottom:4px}.signal-leads-heading p:not(.eyebrow){margin:0;color:var(--muted);font-size:.8rem}.signal-leads-heading>a{display:inline-flex;align-items:center;gap:7px;min-height:38px;padding:7px 10px;border:1px solid #9bcfc3;border-radius:8px;background:#fff;color:#086357;font-size:.78rem;font-weight:800;text-decoration:none;white-space:nowrap}.signal-leads-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.signal-lead-preview{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:3px 10px;padding:11px;border:1px solid #d3e8e2;border-radius:9px;background:#fff;color:var(--ink);text-decoration:none}.signal-lead-preview:hover{border-color:#79b8aa}.signal-lead-preview>div:first-child{min-width:0}.signal-lead-preview strong{display:block;color:#086357;font-size:.78rem}.signal-lead-preview>div:first-child>span{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.78rem;font-weight:700}.signal-lead-preview-metrics{display:flex;flex-direction:column;align-items:flex-end;gap:2px;white-space:nowrap}.signal-lead-preview-metrics b{color:#0b1f33;font-size:.78rem}.signal-lead-preview-metrics span{color:#086357;font-size:.78rem;font-weight:800}.signal-lead-preview small{grid-column:1/-1;overflow:hidden;color:var(--muted);font-size:.68rem;text-overflow:ellipsis;white-space:nowrap}@media(max-width:760px){.signal-leads-preview{margin:10px 0 18px;padding:14px}.signal-leads-heading{display:block}.signal-leads-heading>a{margin-top:10px}.signal-leads-grid{grid-template-columns:1fr}.signal-lead-preview{min-height:66px}}
.outlier-price{display:block;margin-top:3px;color:#42617c;font-size:.69rem;font-weight:800;letter-spacing:.07em;line-height:1.48}.outlier-price strong{font:inherit}.outlier-identity .outlier-price{text-align:left}</style>'''


LEADERSHIP_EMBED_SCRIPT = '<script src="./leadership-embed.js"></script>'


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else "—"), quote=True)


def money(value: Any) -> str:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


def signed(value: Any, suffix: str = "") -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    return f"{'+' if number > 0 else ''}{number:.2f}{suffix}"


def market_pulse_card(pulse: Dict[str, Any]) -> str:
    """Render source-backed broad-market context; never infer values on failure."""
    label = esc(pulse.get("label") or "US market")
    source = esc(pulse.get("source") or "Verified market source")
    if not pulse.get("available"):
        return (
            f'<div class="market-pulse unavailable-pulse"><div class="pulse-heading"><span>US market pulse</span>'
            f'<small>Broad equity context</small></div><strong>Market context unavailable</strong>'
            f'<p>Verified benchmark data will return when the source recovers.</p></div>'
        )
    distance = float(pulse.get("distance_200d_pct") or 0)
    daily = float(pulse.get("daily_change_pct") or 0)
    monthly = float(pulse.get("month_change_pct") or 0)
    direction = "up" if daily > 0 else "down" if daily < 0 else "flat"
    regime = "Above 200D" if distance >= 0 else "Below 200D"
    regime_class = "up" if distance >= 0 else "down"
    return (
        f'<div class="market-pulse"><div class="pulse-heading"><span>US market pulse</span><small>Broad equity context</small></div>'
        f'<div class="pulse-main"><div><b>{label}</b><strong>{float(pulse.get("close")):,.2f}</strong></div>'
        f'<span class="pulse-change {direction}">{"▲" if daily > 0 else "▼" if daily < 0 else "—"} {signed(daily, "%")}<small> today</small></span></div>'
        f'<div class="pulse-metrics"><span><b class="{regime_class}">{regime}</b><small>{signed(distance, "%")} vs 200D</small></span>'
        f'<span><b class="{"up" if monthly > 0 else "down" if monthly < 0 else "flat"}">{signed(monthly, "%")}</b><small>one month</small></span></div>'
        f'</div>'
    )


def condition_key(value: str) -> str:
    return {
        "At target": "at",
        "Slightly below target": "below",
        "Near target from above": "above",
    }.get(value, "neutral")


def rows_for_period(rows: Iterable[Dict[str, Any]], period: str) -> List[Dict[str, Any]]:
    return sorted(
        (row for row in rows if row.get("period") == period),
        key=lambda row: (float(row.get("distance", 9999)), float(row.get("rsi", 9999)), str(row.get("symbol", ""))),
    )


def earnings_mark(row: Dict[str, Any]) -> str:
    """Render a compact, no-height-increase alert for earnings within five days."""
    try:
        days = int(row.get("earnings_days_away"))
        report_date = datetime.fromisoformat(str(row.get("earnings_date"))).date()
    except (TypeError, ValueError):
        return ""
    if not 0 <= days <= 5:
        return ""
    timing = str(row.get("earnings_timing") or "").strip()
    when = "today" if days == 0 else f"in {days} day{'s' if days != 1 else ''}"
    detail = f"Earnings expected {when} — {report_date.strftime('%a, %b')} {report_date.day}"
    if timing:
        detail += f" ({timing})"
    label = "E·Today" if days == 0 else f"E·{days}d"
    return f'<span class="earnings-mark" aria-label="{esc(detail)}" title="{esc(detail)}">{label}</span>'


def ma_200_mark(row: Dict[str, Any]) -> str:
    """Render a compact daily-200SMA fact tag; it is never a rank input."""
    context = row.get("ma_200")
    if not isinstance(context, dict):
        return ('<span class="ma-200-mark ma-unavailable" aria-label="Daily 200-day moving-average context is unavailable for this research snapshot" '
                'title="Daily 200-day moving-average context is unavailable for this research snapshot">200D unavailable</span>')
    state = str(context.get("state") or "")
    labels = {
        "above": "Above 200D",
        "rising_above": "Rising above 200D",
        "rising_toward": "Rising toward 200D",
        "below": "Below 200D",
    }
    try:
        sma = float(context["sma_200"])
        distance = float(context["distance_pct"])
    except (KeyError, TypeError, ValueError):
        return ""
    label = labels.get(state)
    if not label:
        return ('<span class="ma-200-mark ma-unavailable" aria-label="Daily 200-day moving-average context is unavailable for this research snapshot" '
                'title="Daily 200-day moving-average context is unavailable for this research snapshot">200D unavailable</span>')
    detail = f"Daily 200-day simple moving average ${sma:,.2f}; price {signed(distance, '%')} from the 200D. Trend context only; not part of BTH qualification or rank."
    progress = str(context.get('progress') or 'neutral')
    progress_marks = {
        'up': ('▲', 'Improving relative to the daily 200D over five trading sessions'),
        'down': ('▼', 'Worsening relative to the daily 200D over five trading sessions'),
    }
    marker = ''
    if progress in progress_marks:
        icon, progress_detail = progress_marks[progress]
        marker = (f'<span class="ma-200-progress ma-200-progress-{progress}" aria-label="{esc(progress_detail)}" '
                  f'title="{esc(progress_detail)}">{icon}</span>')
    tone = "above" if state in {"above", "rising_above"} else "toward" if state == "rising_toward" else "below"
    return f'<span class="ma-200-mark ma-{tone}" aria-label="{esc(detail)}" title="{esc(detail)}">{esc(label)}{marker}</span>'


def ma_200_state(row: Dict[str, Any]) -> str:
    """Return the persisted daily-200D context state for client-side presentation filters."""
    context = row.get("ma_200")
    state = str(context.get("state") or "") if isinstance(context, dict) else ""
    return state if state in {"above", "rising_above", "rising_toward", "below"} else ""






def desktop_row(row: Dict[str, Any], rank: int, total: int, is_outlier: bool = False) -> str:
    condition = str(row.get("condition", "Research candidate"))
    key = condition_key(condition)
    ret = row.get("return_5_bars_pct")
    rsi_delta = row.get("rsi_change")
    extra = " extra-row" if rank > 12 else ""
    outlier_mark = '<span class="outlier-mark" aria-label="Outlier: appears in three or more timeframes" title="Outlier: appears in three or more timeframes">*</span>' if is_outlier else ''
    earnings = earnings_mark(row)
    ma_200 = ma_200_mark(row)
    return (
        f'<tr class="candidate-row{extra}" data-search="{esc((str(row.get("symbol", "")) + " " + str(row.get("name", ""))).lower())}" '
        f'data-condition="{key}" data-ma-200="{ma_200_state(row)}"><td class="rank">#{rank} / {total}</td>'
        f'<td class="security"><strong>{esc(row.get("name"))}{outlier_mark}</strong><span class="ticker">{esc(row.get("symbol"))}</span>{ma_200}{earnings}'
        f'</td>'
        f'<td class="rsi-cell num"><strong>{float(row.get("rsi", 0)):.2f}</strong><span>{float(row.get("distance", 0)):.2f} from 30</span></td>'
        f'<td><span class="condition {key}">{esc(condition)}</span></td>'
        f'<td class="num {"positive" if isinstance(rsi_delta, (int, float)) and rsi_delta > 0 else "negative" if isinstance(rsi_delta, (int, float)) and rsi_delta < 0 else "muted"}">{signed(rsi_delta)}</td>'
        f'<td class="num"><strong>{money(row.get("price"))}</strong><small class="{ "positive" if isinstance(ret, (int, float)) and ret > 0 else "negative" if isinstance(ret, (int, float)) and ret < 0 else "muted"}">{signed(ret, "%")} · 5-bar</small></td></tr>'
    )


def mobile_card(row: Dict[str, Any], rank: int, total: int, timeframe: str, is_outlier: bool = False) -> str:
    condition = str(row.get("condition", "Research candidate"))
    key = condition_key(condition)
    ret = row.get("return_5_bars_pct")
    delta = row.get("rsi_change")
    # Only mark movement that is actually converging on the reference RSI.
    trend = (
        '<span class="rsi-trend rising" aria-label="RSI rising toward target" title="RSI rising toward target">▲</span>'
        if key == "below" and isinstance(delta, (int, float)) and delta > 0
        else '<span class="rsi-trend falling" aria-label="RSI falling toward target" title="RSI falling toward target">▼</span>'
        if key == "above" and isinstance(delta, (int, float)) and delta < 0
        else '<span class="rsi-trend neutral" aria-label="No established RSI trend" title="No established RSI trend">−</span>'
    )
    outlier_mark = '<span class="outlier-mark" aria-label="Outlier: appears in three or more timeframes" title="Outlier: appears in three or more timeframes">*</span>' if is_outlier else ''
    earnings = earnings_mark(row)
    ma_200 = ma_200_mark(row)
    extra = " extra-row" if rank > 12 else ""
    return (
        f'<article class="candidate-card candidate-row {key}{extra}" data-search="{esc((str(row.get("symbol", "")) + " " + str(row.get("name", ""))).lower())}" data-condition="{key}" data-ma-200="{ma_200_state(row)}">'
        f'<div class="card-top"><div><h3>{esc(row.get("name"))}{outlier_mark}</h3><div class="meta"><span class="ticker">{esc(row.get("symbol"))}</span>{ma_200}{earnings}</div></div>'
        f'<div class="card-price"><small>Last price</small><strong>{money(row.get("price"))}</strong></div></div>'
        f'<div class="rsi-lead"><span>RSI</span><div class="rsi-value"><strong>{float(row.get("rsi", 0)):.2f}</strong>{trend}</div></div>'
        f'<div class="metric-grid"><div><small>Δ RSI</small><strong class="{ "positive" if isinstance(delta, (int, float)) and delta > 0 else "negative" if isinstance(delta, (int, float)) and delta < 0 else "muted"}">{signed(delta)}</strong></div>'
        f'<div><small>5-bar return</small><strong class="{ "positive" if isinstance(ret, (int, float)) and ret > 0 else "negative" if isinstance(ret, (int, float)) and ret < 0 else "muted"}">{signed(ret, "%")}</strong></div>'
        f'<div><small>Timeframe</small><strong>{esc(timeframe)}</strong></div><div><small>Rank</small><strong>#{rank} of {total}</strong></div></div></article>'
    )


def render_dashboard(payload: Dict[str, Any]) -> str:
    settings = payload["settings"]
    target = float(settings["rsi"]["target"])
    rows = list(payload.get("rows") or [])
    periods = list(payload.get("periods") or [])
    scanned = int(payload.get("symbols_scanned") or 0)
    errors = payload.get("errors") or {}
    evaluated = max(0, scanned - len(errors))
    as_of = esc(payload.get("as_of_et"))
    context = esc(payload.get("research_context")) if payload.get("research_context") else "Regular-session, no-lookahead research snapshot."
    market_pulse = market_pulse_card(payload.get("market_pulse") or {})
    labels = settings["period_timeframes"]
    symbol_periods: Dict[str, set[str]] = {}
    for row in rows:
        symbol = str(row.get("symbol", "")).strip()
        period = str(row.get("period", "")).strip()
        if symbol and period:
            symbol_periods.setdefault(symbol, set()).add(period)
    outlier_symbols = {symbol for symbol, appearances in symbol_periods.items() if len(appearances) >= 3}
    earnings_symbols = {
        str(row.get("symbol", "")).strip()
        for row in rows
        if str(row.get("symbol", "")).strip() and bool(earnings_mark(row))
    }
    ma_200_rising_symbols = {
        str(row.get("symbol", "")).strip()
        for row in rows
        if str(row.get("symbol", "")).strip()
        and (
            ma_200_state(row) in {"rising_above", "rising_toward"}
            or str((row.get("ma_200") or {}).get("progress") or "") == "up"
        )
    }
    period_sections: List[str] = []
    nav: List[str] = []
    counts: List[str] = []
    for index, period in enumerate(periods):
        title = str(labels[period]["label"])
        status = str(labels[period].get("status") or "").strip()
        completed_note = f'<p class="completed-note">{esc(status)}</p>' if status else ""
        scoped = rows_for_period(rows, period)
        slug = f"period-{period}"
        nav.append(f'<a href="#{slug}">{esc(title)} <b>{len(scoped)}</b></a>')
        total = len(scoped)
        desktop = "".join(
            desktop_row(row, rank, total, str(row.get("symbol", "")) in outlier_symbols)
            for rank, row in enumerate(scoped, 1)
        )
        cards = "".join(
            mobile_card(row, rank, total, title, str(row.get("symbol", "")) in outlier_symbols)
            for rank, row in enumerate(scoped, 1)
        )
        if not desktop:
            desktop = '<tr><td colspan="6" class="empty">No full-universe names were within the configured RSI proximity band.</td></tr>'
            cards = '<p class="empty">No full-universe names were within the configured RSI proximity band.</p>'
        reveal = (f'<button class="reveal" type="button" data-count="{len(scoped) - 12}">View {len(scoped) - 12} more candidates</button>' if len(scoped) > 12 else '')
        period_sections.append(
            f'<section id="{slug}" class="timeframe-section"><div class="section-heading"><div><p class="eyebrow">Independent timeframe ranking</p><h2>{esc(title)} RSI Treasure Hunt</h2><p>Target RSI {target:.0f} · eligible band {target - float(settings["rsi"]["slightly_below_points"]):.0f}–{target + float(settings["rsi"]["near_above_points"]):.0f}</p>{completed_note}</div><span class="count-pill">{len(scoped)} candidates</span></div><div class="table-shell"><table><colgroup><col class="c-rank"><col class="c-security"><col class="c-rsi"><col class="c-condition"><col class="c-delta"><col class="c-price"></colgroup><thead><tr><th>#</th><th>Security</th><th class="num">RSI / distance</th><th>Condition</th><th class="num">Δ RSI</th><th class="num">Price / recent move</th></tr></thead><tbody>{desktop}</tbody></table></div><div class="mobile-list">{cards}</div>{reveal}</section>'
        )
    outlier_cards: List[str] = []
    for symbol in sorted(outlier_symbols, key=lambda item: (-len(symbol_periods[item]), item)):
        appearances = [row for row in rows if str(row.get("symbol", "")) == symbol]
        closest = min(appearances, key=lambda row: float(row.get("distance", 9999)))
        timeframe_names = [str(labels[period]["label"]) for period in periods if period in symbol_periods[symbol]]
        outlier_cards.append(
            f'<article class="outlier-card"><div class="outlier-identity"><h3>{esc(closest.get("name"))}</h3><div class="outlier-meta"><span class="ticker">{esc(symbol)}</span>{ma_200_mark(closest)}</div><div class="outlier-price"><strong>{money(closest.get("price"))}</strong></div></div><div class="outlier-side"><div class="outlier-timeframes">{esc(" · ".join(timeframe_names))}</div><div class="outlier-rsi"><small>Closest RSI</small><strong>{float(closest.get("rsi", 0)):.2f}</strong></div></div></article>'
        )
    outlier_body = "".join(outlier_cards) if outlier_cards else '<p class="empty">No names currently appear in three or more timeframes.</p>'
    outlier_section = (
        f'<section id="outliers" class="outlier-section"><div class="section-heading"><div><p class="eyebrow">Cross-timeframe concentration</p><h2>Outliers</h2></div><span class="count-pill">{len(outlier_cards)} names</span></div><div class="outlier-grid">{outlier_body}</div></section>'
    )
    state_label = "Provisional 4H reading" if "provisional" in context.lower() else "Confirmed research window"
    html_out = f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#0b1f33"><meta name="mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"><meta name="apple-mobile-web-app-title" content="BTH"><title>Butterfly Treasure Hunt — {as_of}</title><link rel="manifest" href="./manifest.webmanifest"><link rel="apple-touch-icon" href="./apple-touch-icon.png"><link rel="icon" href="./favicon.ico" sizes="any"><link rel="icon" href="./icon-192.png" type="image/png" sizes="192x192"><link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&display=swap" rel="stylesheet"><style>
:root{{--canvas:#eef2f6;--paper:#fff;--surface:#f8fafc;--ink:#0b1f33;--muted:#627386;--line:#dce5ec;--copper:#a9632d;--copper-soft:#fff4ea;--teal:#087368;--teal-soft:#e8f5f2;--slate:#42617c;--slate-soft:#eef3f7;--rose:#a63e4a;--rose-soft:#fff1f3}}*{{box-sizing:border-box}}html{{background:var(--canvas);scroll-behavior:smooth}}body{{margin:0;max-width:100%;overflow-x:hidden;background:radial-gradient(1000px 500px at 8% -8%,#dcebe9 0%,transparent 67%),var(--canvas);color:var(--ink);font:15px/1.48 Manrope,ui-sans-serif,system-ui,sans-serif;font-variant-numeric:tabular-nums}}.page{{width:min(1500px,calc(100% - 40px));margin:28px auto 48px;padding:clamp(24px,3vw,42px);background:var(--paper);border:1px solid #dbe4ec;box-shadow:0 20px 54px #15304a18}}.eyebrow{{margin:0 0 9px;color:var(--copper);font-size:.68rem;font-weight:800;letter-spacing:.13em;text-transform:uppercase}}h1,h2,h3,p{{margin-top:0}}h1{{max-width:900px;margin-bottom:14px;font-size:clamp(2.3rem,5.1vw,4.6rem);font-weight:800;letter-spacing:-.065em;line-height:.94}}h2{{margin-bottom:6px;font-size:1.3rem;letter-spacing:-.035em}}h3{{margin-bottom:5px;font-size:1.1rem;letter-spacing:-.03em}}.header{{padding-bottom:27px;border-bottom:1px solid var(--line)}}.header-meta,.status-row{{display:flex;flex-wrap:wrap;gap:8px;color:var(--muted);font-size:.77rem;font-weight:700}}.header-meta span,.status-row span{{padding:7px 10px;border:1px solid var(--line);border-radius:999px;background:var(--surface)}}.status-row{{margin-top:11px}}.status-row .provisional{{border-color:#f0cfac;background:var(--copper-soft);color:#89511f}}.status-row .confirmed{{border-color:#bfe1d8;background:var(--teal-soft);color:#086357}}.overview{{display:grid;grid-template-columns:minmax(210px,.9fr) minmax(340px,1.55fr) minmax(225px,.9fr);gap:10px;margin:22px 0 12px}}.overview-primary,.overview-stat,.market-pulse{{min-height:114px;padding:17px;border:1px solid var(--line);border-radius:11px;background:var(--paper)}}.market-pulse{{position:relative;overflow:hidden;border-color:#e2c8b3;background:linear-gradient(125deg,#fff6ee 0%,#fff 69%)}}.market-pulse:after{{position:absolute;right:-25px;bottom:-70px;width:165px;height:165px;border:22px solid rgba(169,99,45,.08);border-radius:50%;content:""}}.pulse-heading{{position:relative;z-index:1;display:flex;align-items:center;justify-content:space-between;gap:8px}}.pulse-heading span,.pulse-heading small{{color:#86664f;font-size:.64rem;font-weight:800;letter-spacing:.075em;text-transform:uppercase}}.pulse-heading small{{letter-spacing:.02em;text-transform:none;white-space:nowrap}}.pulse-main{{position:relative;z-index:1;display:flex;align-items:flex-end;justify-content:space-between;gap:12px;margin-top:8px}}.pulse-main b{{display:block;color:#4e351f;font-size:.76rem;font-weight:800}}.pulse-main strong{{display:block;color:#1c2a3c;font-size:1.72rem;font-weight:800;letter-spacing:-.05em;line-height:1.04}}.pulse-change{{font-size:.8rem;font-weight:800;white-space:nowrap}}.pulse-change small{{margin-left:3px;color:var(--muted);font-size:.64rem;font-weight:700}}.pulse-metrics{{position:relative;z-index:1;display:flex;gap:22px;margin-top:13px}}.pulse-metrics span{{display:grid;gap:2px}}.pulse-metrics b{{font-size:.76rem;font-weight:800}}.pulse-metrics small,.pulse-source{{color:var(--muted);font-size:.64rem;font-weight:700}}.pulse-source{{position:relative;z-index:1;display:block;margin-top:8px;font-size:.59rem;white-space:nowrap}}.unavailable-pulse{{border-color:var(--line);background:#f8fafc}}.unavailable-pulse strong{{position:relative;z-index:1;display:block;margin-top:10px;font-size:1.14rem}}.unavailable-pulse p{{position:relative;z-index:1;margin:4px 0 0;color:var(--muted);font-size:.72rem}}.overview-primary{{border-left:5px solid var(--copper);background:linear-gradient(120deg,var(--copper-soft),#fff 72%)}}.overview span,.overview small{{display:block;color:var(--muted);font-size:.67rem;font-weight:800;letter-spacing:.07em;text-transform:uppercase}}.overview-primary strong{{display:block;margin:8px 0 3px;color:#7f431d;font-size:1.75rem;letter-spacing:-.05em}}.overview-stat strong{{display:block;margin:12px 0 2px;font-size:1.5rem;letter-spacing:-.045em}}.overview-primary p,.overview-stat small{{margin:0;font-size:.76rem;font-weight:600;letter-spacing:0;text-transform:none}}.coverage-detail{{display:flex;align-items:end;justify-content:space-between;gap:12px}}.coverage-detail>div{{min-width:0}}.outlier-count{{display:block;flex:0 0 auto;min-width:86px;padding:8px 10px;border-left:1px solid var(--line);color:var(--teal);text-align:right;text-decoration:none}}.outlier-count:hover{{background:var(--teal-soft)}}.outlier-count:focus-visible{{outline:3px solid #08736833;outline-offset:2px;border-radius:7px}}.outlier-count span,.outlier-count small{{color:var(--teal);font-size:.62rem;font-weight:800;letter-spacing:.07em;text-transform:uppercase}}.outlier-count strong{{margin:1px 0 0;color:#086357;font-size:1.5rem;line-height:1.05}}.outlier-count small{{margin:2px 0 0;font-size:.59rem;font-weight:700;letter-spacing:0;text-transform:none}}.research-note{{margin:0 0 18px;padding:14px 16px;border-left:3px solid #d8a374;background:#fcfaf7;color:#5d4a3b;font-size:.82rem}}.research-note strong{{color:var(--ink)}}.toolbar{{position:sticky;top:8px;z-index:5;display:flex;flex-wrap:nowrap;align-items:center;gap:9px;margin:0 0 22px;padding:9px;border:1px solid var(--line);border-radius:11px;background:#f8fafceF;box-shadow:0 9px 22px #15304a0d;backdrop-filter:blur(10px)}}.search{{position:relative;flex:1 1 360px;min-width:220px}}input,select{{min-height:42px;border:1px solid #cad7e1;border-radius:8px;background:#fff;color:var(--ink);font:inherit}}input{{width:100%;padding:0 12px}}select{{min-width:155px;padding:0 42px 0 12px;-webkit-appearance:none;appearance:none;background:#fff url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='14' height='8' viewBox='0 0 14 8'%3E%3Cpath d='m1 1 6 6 6-6' fill='none' stroke='%230b1f33' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") no-repeat right 17px center;background-size:14px 8px}}input:focus,select:focus{{outline:0;border-color:var(--copper);box-shadow:0 0 0 3px #a9632d20}}.shown{{color:var(--muted);font-size:.75rem;font-weight:700;white-space:nowrap}}.shown:empty{{display:none}}.toolbar-insights{{display:flex;flex:0 0 auto;gap:7px}}.toolbar-insight{{display:inline-flex;align-items:center;gap:6px;padding:7px 10px;border:1px solid var(--line);border-radius:999px;background:var(--surface);color:#40566c;font:800 .74rem Manrope,inherit;text-decoration:none;white-space:nowrap}}button.toolbar-insight{{cursor:pointer}}.toolbar-insight:hover,.toolbar-insight.is-active{{border-color:#c98e5d;background:var(--copper-soft);color:#7f431d}}.toolbar-insight b{{color:var(--copper)}}.time-nav{{display:flex;flex:0 1 auto;justify-content:flex-end;gap:7px;overflow-x:auto;margin:0;padding:1px 0 2px}}.time-nav a,.time-nav button{{flex:0 0 auto;padding:7px 10px;border:1px solid var(--line);border-radius:999px;background:var(--surface);color:#40566c;font:inherit;font-size:.74rem;font-weight:800;text-decoration:none;white-space:nowrap}}.time-nav button{{cursor:pointer}}.time-nav a:hover,.time-nav button:hover,.time-nav button.is-active{{border-color:#c98e5d;background:var(--copper-soft);color:#7f431d}}.time-nav b{{color:var(--copper)}}.timeframe-section{{margin-top:28px;scroll-margin-top:85px}}.section-heading{{display:flex;align-items:flex-start;justify-content:space-between;gap:18px;margin-bottom:12px}}.section-heading p:last-child{{margin:0;color:var(--muted);font-size:.8rem}}.count-pill,.condition{{display:inline-flex;align-items:center;width:max-content;border-radius:999px;font-size:.7rem;font-weight:800;white-space:nowrap}}.count-pill{{padding:6px 9px;border:1px solid #ead0b8;background:var(--copper-soft);color:#865020}}.table-shell{{overflow-x:auto;border:1px solid var(--line);border-radius:11px;background:#fff}}table{{width:100%;min-width:900px;border-collapse:collapse;table-layout:fixed}}.c-rank{{width:7%}}.c-security{{width:20%}}.c-rsi{{width:16%}}.c-condition{{width:24%}}.c-delta{{width:12%}}.c-price{{width:21%}}thead{{position:sticky;top:0;z-index:2}}th{{padding:12px 10px;border-bottom:1px solid #cad7e1;background:#f4f7f9;color:var(--muted);font-size:.64rem;font-weight:800;letter-spacing:.07em;text-align:left;text-transform:uppercase}}th.num,.num{{text-align:right}}td{{padding:14px 10px;border-bottom:1px solid var(--line);vertical-align:middle}}tbody tr:hover{{background:#fbf7f3}}tbody tr:last-child td{{border-bottom:0}}.rank{{color:var(--muted);font-weight:800;white-space:nowrap}}.security{{overflow-wrap:anywhere}}.rsi-cell{{text-align:right}}.security strong{{display:block;font-size:1.03rem;letter-spacing:-.025em}}.outlier-mark{{display:inline-block;margin-left:2px;color:#087368;font-size:.76em;font-weight:800;line-height:1;vertical-align:baseline;transform:translate(.08em,-.16em);transform-origin:center}}.security small,.rsi-cell span,td small{{display:block;margin-top:3px;color:var(--muted);font-size:.72rem;font-weight:600}}.ticker{{color:var(--copper);font-size:.69rem;font-weight:800;letter-spacing:.07em}}.security .ticker{{display:inline-block;margin-top:4px;margin-right:8px}}.rsi-cell strong{{font-size:1.15rem;letter-spacing:-.03em}}.condition{{padding:5px 8px;border:1px solid transparent}}.condition.at{{color:#824716;border-color:#e5c4a6;background:var(--copper-soft)}}.condition.below{{color:#375d80;border-color:#c9dce9;background:var(--slate-soft)}}.condition.above{{color:#086357;border-color:#bfe1d8;background:var(--teal-soft)}}.positive{{color:var(--teal)!important}}.negative{{color:var(--rose)!important}}.muted{{color:var(--muted)!important}}.mobile-list{{display:none}}.extra-row{{display:none}}.timeframe-section.is-expanded tr.extra-row{{display:table-row}}.reveal{{display:block;margin:12px auto 0;padding:9px 13px;border:1px solid #d6b08d;border-radius:999px;background:#fff;color:#8a4d20;font:700 .74rem Manrope,inherit;cursor:pointer}}.reveal:hover{{background:var(--copper-soft)}}.empty{{padding:30px 14px;color:var(--muted);text-align:center}}.is-hidden{{display:none!important}}.outlier-section{{margin-top:34px;padding:22px;border:1px solid #bfe1d8;border-radius:14px;background:linear-gradient(135deg,#eef9f6,#fff 62%)}}.outlier-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:10px}}.outlier-card{{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:start;gap:12px;padding:12px;border:1px solid #cfe9e1;border-radius:10px;background:#fff}}.outlier-card h3{{margin-bottom:2px}}.outlier-side{{display:grid;justify-items:end;gap:6px;text-align:right}}.outlier-timeframes{{color:#42617c;font-size:.72rem;font-weight:700;line-height:1.25}}.outlier-rsi{{text-align:right}}.outlier-rsi small{{display:block;color:var(--muted);font-size:.6rem;font-weight:800;letter-spacing:.06em;text-transform:uppercase}}.outlier-rsi strong{{display:block;margin-top:3px;color:#087368;font-size:1.15rem}}footer{{display:flex;justify-content:space-between;gap:16px;margin-top:30px;padding-top:18px;border-top:1px solid var(--line);color:#8b98a5;font-size:.69rem;font-weight:600;line-height:1.55}}footer span:last-child{{text-align:right}}@media(max-width:900px){{.overview{{grid-template-columns:minmax(210px,1fr) minmax(270px,1.3fr)}}.market-pulse{{grid-column:1 / -1}}.overview-primary,.overview-stat{{padding:14px}}}}@media(max-width:760px){{body{{background:linear-gradient(180deg,#f4f8f8 0,#fff 26rem)}}.page{{width:100%;min-height:100vh;margin:0;padding:calc(20px + env(safe-area-inset-top)) 14px 36px;border:0;box-shadow:none}}h1{{font-size:clamp(2.35rem,11vw,3.35rem)}}.header{{padding-bottom:22px}}.header-meta{{display:block}}.header-meta span{{display:table;margin-top:5px}}.overview{{grid-template-columns:1fr 1fr;gap:8px}}.market-pulse{{grid-column:1 / -1;order:-1;min-height:128px;padding:15px}}.overview-primary{{grid-column:1 / -1;min-height:106px}}.overview-stat{{grid-column:1 / -1;min-height:88px;padding:13px}}.overview-stat strong{{margin-top:8px;font-size:1.25rem}}.overview-stat small{{font-size:.7rem}}.outlier-count{{min-width:76px;padding:6px 8px}}.outlier-count strong{{font-size:1.25rem}}.research-note{{margin-bottom:15px;font-size:.79rem}}.toolbar{{top:calc(env(safe-area-inset-top) + 8px);flex-wrap:wrap;padding:9px;margin-bottom:16px}}.search{{flex-basis:100%}}input{{min-height:46px;font-weight:600}}select{{flex:1;min-width:0;font-size:.78rem;font-weight:700}}.shown{{margin-left:auto}}.toolbar-insights{{display:none}}.time-nav{{flex:1 0 100%;justify-content:flex-start;margin:0}}.section-heading{{gap:10px}}.section-heading h2{{font-size:1.16rem}}.section-heading p:last-child{{font-size:.75rem}}.count-pill{{font-size:.64rem}}.table-shell{{display:none}}.mobile-list{{display:block}}.timeframe-section.is-expanded .candidate-card.extra-row{{display:block}}.candidate-card{{position:relative;overflow:hidden;margin-bottom:12px;padding:17px;border:1px solid #dbe4ec;border-radius:14px;background:linear-gradient(145deg,#fff,#fbfcfd);box-shadow:0 9px 22px #15304a0c}}.candidate-card:before{{position:absolute;inset:0 auto 0 0;width:3px;background:linear-gradient(#d8a374,#fff1e5 58%,transparent);content:""}}.candidate-card.below:before{{background:linear-gradient(#9fc0d9,#eef4f8 58%,transparent)}}.candidate-card.above:before{{background:linear-gradient(#95d3c5,#edf9f5 58%,transparent)}}.card-top{{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}}.card-top h3{{font-size:1.08rem}}.meta{{display:flex;flex-wrap:wrap;gap:5px;margin-top:4px;color:var(--muted);font-size:.69rem;font-weight:600}}.card-price{{min-width:85px;padding-left:11px;border-left:1px solid var(--line);text-align:right}}.card-price small,.metric-grid small{{display:block;color:var(--muted);font-size:.63rem;font-weight:800;letter-spacing:.06em;text-transform:uppercase}}.card-price strong{{display:block;margin-top:3px;font-size:1.04rem;letter-spacing:-.025em;white-space:nowrap}}.rsi-lead{{margin:17px 0 10px}}.rsi-lead span{{color:var(--copper);font-size:.68rem;font-weight:800;letter-spacing:.08em;text-transform:uppercase}}.rsi-lead strong{{display:block;margin:2px 0;font-size:2.1rem;letter-spacing:-.06em;line-height:1}}.rsi-value{{display:flex;align-items:center;gap:9px;margin-top:2px}}.rsi-trend{{display:inline-flex;align-items:center;justify-content:center;width:21px;height:21px;border-radius:50%;font-size:.62rem;font-weight:800;line-height:1}}.rsi-trend.rising{{background:#e8f5f2;color:#087368}}.rsi-trend.falling{{background:#fff1f3;color:#a63e4a}}.rsi-trend.neutral{{background:#eef3f7;color:#627386;font-size:0}}.rsi-trend.neutral:after{{content:"−";font-size:1rem;font-weight:900;line-height:1;transform:scaleX(1.28)}}.metric-grid{{display:grid;grid-template-columns:1fr 1fr;gap:1px;margin-top:14px;overflow:hidden;border:1px solid var(--line);border-radius:9px;background:var(--line)}}.metric-grid>div{{min-height:64px;padding:10px;background:#fff}}.metric-grid strong{{display:block;margin-top:5px;font-size:.9rem}}.outlier-section{{padding:17px 14px}}.outlier-card{{grid-template-columns:minmax(0,1fr) auto;gap:8px;padding:12px}}.outlier-side{{gap:5px}}.outlier-timeframes{{padding:0;border:0;font-size:.68rem}}footer{{display:flex;justify-content:space-between;font-size:.66rem}}}}@media(max-width:340px){{.overview-primary strong{{font-size:1.45rem}}.overview-stat span,.metric-grid small{{font-size:.58rem}}}}
.earnings-mark{{display:inline-flex;align-items:center;margin-left:6px;padding:1px 5px;border:1px solid #e5bf76;border-radius:999px;background:#fff7df;color:#875b0a;font-size:.64rem;font-weight:800;letter-spacing:.02em;line-height:1.35;vertical-align:middle;white-space:nowrap}}</style><style>.ma-200-mark{{display:inline-flex;align-items:center;margin-left:6px;padding:1px 5px;border:1px solid;border-radius:999px;font-size:.60rem;font-weight:800;letter-spacing:.015em;line-height:1.35;vertical-align:middle;white-space:nowrap}}.ma-above{{color:#086357;border-color:#bfe1d8;background:#e8f5f2}}.ma-toward{{color:#875b0a;border-color:#e5bf76;background:#fff7df}}.ma-below{{color:#755061;border-color:#e8c8d0;background:#fff4f6}}.ma-unavailable{{color:#627386;border-color:#d6e0e7;background:#f4f7f9}}.ma-200-progress{{display:inline-block;margin-left:4px;font-size:.82em;font-weight:900;line-height:1;vertical-align:baseline}}.ma-200-progress-up{{color:#087368}}.ma-200-progress-down{{color:#a63e4a}}.winnow-marker{{display:inline-flex;align-items:center;margin-left:6px;padding:1px 5px;border:1px solid;border-radius:999px;font-size:.60rem;font-weight:800;letter-spacing:.015em;line-height:1.35;vertical-align:middle;white-space:nowrap}}.winnow-appearance{{color:#9a6508;border-color:#e5bf76;background:#fff7df}}.winnow-outlier{{color:#086357;border-color:#bfe1d8;background:#e8f5f2}}</style></head><body><main class="page"><header class="header"><p class="eyebrow">Butterfly research</p><h1>BTH</h1><div class="header-meta"><span>{as_of}</span></div></header><section class="overview"><div class="overview-primary"><span>Research findings</span><strong>{len(rows)} Candidates</strong><p>Across the active independently ranked research timeframes.</p></div>{market_pulse}<div class="overview-stat"><span>Coverage</span><div class="coverage-detail"><div><strong>{evaluated}/{scanned}</strong><small>{len(errors)} data issue{'s' if len(errors) != 1 else ''}</small></div><a class="outlier-count" href="#outliers" aria-label="Jump to {len(outlier_cards)} outliers"><span>Outliers</span><strong>{len(outlier_cards)}</strong><small>3+ timeframes</small></a></div></div>{''.join(counts)}</section><section class="toolbar" aria-label="Candidate controls"><label class="search"><input id="search" type="search" placeholder="Search company or ticker" aria-label="Search" autocomplete="off"></label><select id="condition" aria-label="Filter conditions"><option value="all">All conditions</option><option value="at">At reference</option><option value="below">Slightly below</option><option value="above">Near from above</option></select><span id="shown" class="shown">{len(rows)} shown</span><nav class="time-nav" aria-label="Timeframe sections">{''.join(nav)}<a href="#outliers" aria-label="Jump to {len(outlier_cards)} outliers">Outliers <b>{len(outlier_cards)}</b></a><button id="earnings-filter" type="button" aria-pressed="false" title="Show candidates reporting earnings within five calendar days">Earnings <b>{len(earnings_symbols)}</b></button><button id="ma-200-filter" type="button" aria-pressed="false" title="Show names rising above/toward the daily 200D or with an improving five-session 200D relationship">200D ▲ <b>{len(ma_200_rising_symbols)}</b></button><a href="leads/" aria-label="Open Signal Leads">Signal Leads</a></nav></section>{''.join(period_sections)}{outlier_section}<footer><span>Source: Yahoo Finance · 200D tags are daily trend context only and do not qualify or rank a candidate.</span><span>Last updated: {as_of}</span> · Version 1.0.0</footer></main><script>if('serviceWorker'in navigator)window.addEventListener('load',()=>navigator.serviceWorker.register('./service-worker.js',{{scope:'./'}}).catch(()=>{{}}));(()=>{{const search=document.getElementById('search'),condition=document.getElementById('condition'),earnings=document.getElementById('earnings-filter'),ma200=document.getElementById('ma-200-filter'),shown=document.getElementById('shown');const apply=()=>{{const term=search.value.trim().toLowerCase(),state=condition.value,earningsOnly=earnings.classList.contains('is-active'),ma200Only=ma200.classList.contains('is-active');document.querySelectorAll('.candidate-row').forEach(row=>{{const ok=(!term||row.dataset.search.includes(term))&&(state==='all'||row.dataset.condition===state)&&(!earningsOnly||row.querySelector('.earnings-mark'))&&(!ma200Only||['rising_above','rising_toward'].includes(row.getAttribute('data-ma-200'))||row.querySelector('.ma-200-progress-up'));row.classList.toggle('is-hidden',!ok);}});document.querySelectorAll('.timeframe-section').forEach(section=>section.classList.toggle('is-hidden',![...section.querySelectorAll('tbody .candidate-row')].some(row=>!row.classList.contains('is-hidden'))));const visible=[...document.querySelectorAll('tbody .candidate-row')].filter(row=>!row.classList.contains('is-hidden')).length;shown.textContent=(term||state!=='all'||earningsOnly||ma200Only)?`${{visible}} matching`:'';}};search.addEventListener('input',apply);condition.addEventListener('change',apply);earnings.addEventListener('click',()=>{{const active=earnings.classList.toggle('is-active');earnings.setAttribute('aria-pressed',String(active));apply();}});ma200.addEventListener('click',()=>{{const active=ma200.classList.toggle('is-active');ma200.setAttribute('aria-pressed',String(active));apply();}});apply();}})();</script><script>(()=>{{const search=document.getElementById('search'),condition=document.getElementById('condition'),earnings=document.getElementById('earnings-filter'),ma200=document.getElementById('ma-200-filter');const expand=()=>{{if(search.value.trim()||condition.value!=='all'||earnings.classList.contains('is-active')||ma200.classList.contains('is-active'))document.querySelectorAll('.timeframe-section').forEach(s=>s.classList.add('is-expanded'));}};search.addEventListener('input',expand);condition.addEventListener('change',expand);earnings.addEventListener('click',expand);ma200.addEventListener('click',expand);document.querySelectorAll('.reveal').forEach(button=>button.addEventListener('click',()=>{{const section=button.closest('.timeframe-section');section.classList.add('is-expanded');button.remove();}}));}})();</script></body></html>'''
    # A resumed iOS standalone PWA can retain its prior document in memory.
    # Insert non-template JavaScript after rendering to avoid stale research data.
    return html_out.replace("</body>", SIGNAL_LEADS_EMBED_SCRIPT + LEADERSHIP_EMBED_SCRIPT + LIVE_REFRESH_SCRIPT + '<script defer src="/_vercel/insights/script.js"></script></body>')
