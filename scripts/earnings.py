#!/usr/bin/env python3
"""Best-effort upcoming-earnings enrichment for BTH candidates.

The Nasdaq calendar is queried only for names already selected by the RSI screen.
A calendar outage must never suppress a BTH research snapshot.
"""
from __future__ import annotations

import json
import urllib.request
from datetime import date, timedelta
from typing import Any, Dict, Iterable

NASDAQ_EARNINGS_URL = "https://api.nasdaq.com/api/calendar/earnings?date={date}"
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com/",
}
TIMING_LABELS = {
    "time-pre-market": "BMO",
    "time-after-hours": "AMC",
}


def upcoming_earnings(symbols: Iterable[str], start_date: date, days_ahead: int = 5, timeout: float = 10.0) -> Dict[str, Dict[str, Any]]:
    """Return expected earnings in the inclusive 0..days_ahead calendar-day window.

    Values are intentionally compact, but retain the ISO date and timing for the
    renderer's accessible tooltip. The result is empty if the upstream calendar is
    unavailable or incomplete.
    """
    wanted = {str(symbol).upper().strip() for symbol in symbols if str(symbol).strip()}
    found: Dict[str, Dict[str, Any]] = {}
    if not wanted:
        return found
    for offset in range(days_ahead + 1):
        report_date = start_date + timedelta(days=offset)
        request = urllib.request.Request(
            NASDAQ_EARNINGS_URL.format(date=report_date.isoformat()), headers=HEADERS
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                rows = ((json.load(response).get("data") or {}).get("rows") or [])
        except Exception:
            continue
        for item in rows:
            symbol = str(item.get("symbol") or "").upper().strip()
            if symbol not in wanted or symbol in found:
                continue
            timing = str(item.get("time") or "")
            found[symbol] = {
                "earnings_date": report_date.isoformat(),
                "earnings_days_away": offset,
                "earnings_timing": TIMING_LABELS.get(timing),
            }
    return found
