"""Yahoo chart fetch, Wilder RSI and US market time helpers."""
from __future__ import annotations
import json, math, urllib.parse, urllib.request
from datetime import datetime
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

def local_market_time(market: str, now_utc: datetime) -> datetime:
    return now_utc.astimezone(ZoneInfo("America/New_York"))

def fetch_chart(symbol: str, interval: str, range_: str, min_bars: int = 15,
                timeout_seconds: float = 8.0) -> Tuple[List[int], List[float], List[float]]:
    params = {"interval": interval, "range": range_, "includePrePost": "false"}
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol, safe="") + "?" + urllib.parse.urlencode(params))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    result = payload.get("chart", {}).get("result") or []
    if not result:
        raise RuntimeError(f"no chart result: {payload.get('chart', {}).get('error')}")
    r0 = result[0]
    timestamps = r0.get("timestamp") or []
    quote = (((r0.get("indicators") or {}).get("quote") or [{}])[0])
    closes, raw_volumes = quote.get("close") or [], quote.get("volume") or []
    pairs = []
    for idx, (ts, close) in enumerate(zip(timestamps, closes)):
        if close is None or not math.isfinite(float(close)):
            continue
        volume = raw_volumes[idx] if idx < len(raw_volumes) else 0
        if volume is None or not math.isfinite(float(volume)):
            volume = 0
        pairs.append((int(ts), float(close), float(volume)))
    if len(pairs) < min_bars:
        raise RuntimeError(f"insufficient bars: {len(pairs)} < {min_bars}")
    return [p[0] for p in pairs], [p[1] for p in pairs], [p[2] for p in pairs]

def rsi_wilder_series(closes: List[float], period: int = 14) -> List[Optional[float]]:
    if len(closes) < period + 1:
        raise ValueError("not enough closes")
    values: List[Optional[float]] = [None] * len(closes)
    gains = [max(closes[i] - closes[i-1], 0.0) for i in range(1, period + 1)]
    losses = [max(closes[i-1] - closes[i], 0.0) for i in range(1, period + 1)]
    avg_gain, avg_loss = sum(gains) / period, sum(losses) / period
    values[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    for i in range(period + 1, len(closes)):
        delta = closes[i] - closes[i-1]
        avg_gain = ((avg_gain * (period - 1)) + max(delta, 0.0)) / period
        avg_loss = ((avg_loss * (period - 1)) + max(-delta, 0.0)) / period
        values[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    return values
