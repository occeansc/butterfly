#!/usr/bin/env python3
"""Butterfly monitor: multi-signal market scan engine (see history.py)."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import urllib.parse
import urllib.request
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
BUTTERFLY_BASE = BASE
# Optional path overrides make isolated historical replays possible without ever
# touching the production config or alert/debounce state.
CONFIG_PATH = Path(os.environ.get("BUTTERFLY_CONFIG_PATH", str(BUTTERFLY_BASE / "monitor-config.json"))).expanduser()
STATE_PATH = Path(os.environ.get("BUTTERFLY_STATE_PATH", str(BUTTERFLY_BASE / "state.json"))).expanduser()
USER_AGENT = "Mozilla/5.0 Butterfly/1.0"
HIGH_LIQUIDITY_BASKET_PATH = BUTTERFLY_BASE / "basket.json"
_HIGH_LIQUIDITY_SYMBOLS_CACHE: Optional[set[str]] = None

MARKET_WINDOWS = {
    # Regular session plus short post-close buffer so final bars can settle.
    "US": {"tz": "America/New_York", "start": dtime(9, 30), "end": dtime(17, 0)},
    "TW": {"tz": "Asia/Taipei", "start": dtime(9, 0), "end": dtime(14, 30)},
    "KR": {"tz": "Asia/Seoul", "start": dtime(9, 0), "end": dtime(16, 30)},
    "DE": {"tz": "Europe/Berlin", "start": dtime(9, 0), "end": dtime(18, 0)},
    "FR": {"tz": "Europe/Paris", "start": dtime(9, 0), "end": dtime(18, 0)},
    "SE": {"tz": "Europe/Stockholm", "start": dtime(9, 0), "end": dtime(18, 0)},
}

DEFAULT_EMA_ASSESSMENTS = {
    # These are local exchange times. For US names, this means one mid-session
    # assessment and one pre-close assessment after the 15:30 ET bar is available.
    "US": [{"label": "midday", "time": "12:30"}, {"label": "preclose", "time": "15:30"}],
    "TW": [{"label": "midday", "time": "12:00"}, {"label": "preclose", "time": "13:30"}],
    "KR": [{"label": "midday", "time": "12:00"}, {"label": "preclose", "time": "15:30"}],
    "DE": [{"label": "midday", "time": "12:30"}, {"label": "preclose", "time": "17:30"}],
    "FR": [{"label": "midday", "time": "12:30"}, {"label": "preclose", "time": "17:30"}],
    "SE": [{"label": "midday", "time": "12:30"}, {"label": "preclose", "time": "17:30"}],
}

DEFAULT_DAILY_RSI_CHECKS = {
    # Daily RSI is intentionally sampled once per local trading day to avoid
    # wasting Yahoo requests on a signal that only needs daily cadence.
    "US": [{"label": "daily", "time": "15:30"}],
    "TW": [{"label": "daily", "time": "13:30"}],
    "KR": [{"label": "daily", "time": "15:30"}],
    "DE": [{"label": "daily", "time": "17:30"}],
    "FR": [{"label": "daily", "time": "17:30"}],
    "SE": [{"label": "daily", "time": "17:30"}],
}


def high_liquidity_us_symbols(cfg: Optional[Dict[str, Any]] = None) -> set[str]:
    """Return the maintained high-dollar-volume US basket for ranking boosts."""
    global _HIGH_LIQUIDITY_SYMBOLS_CACHE
    if _HIGH_LIQUIDITY_SYMBOLS_CACHE is not None:
        return _HIGH_LIQUIDITY_SYMBOLS_CACHE
    cfg = cfg or {}
    raw_path = Path(str(cfg.get("high_liquidity_us_top50_path") or HIGH_LIQUIDITY_BASKET_PATH)).expanduser()
    path = raw_path if raw_path.is_absolute() else BUTTERFLY_BASE / raw_path
    symbols: set[str] = set()
    try:
        data = load_json(path, {})
        raw = data.get("symbols", []) if isinstance(data, dict) else []
        if isinstance(raw, list):
            symbols = {str(item).upper() for item in raw if item}
    except Exception:
        symbols = set()
    _HIGH_LIQUIDITY_SYMBOLS_CACHE = symbols
    return symbols


def is_high_liquidity_us_symbol(symbol: str, cfg: Optional[Dict[str, Any]] = None) -> bool:
    return str(symbol).upper() in high_liquidity_us_symbols(cfg)


def market_for_symbol(symbol: str) -> str:
    if symbol.endswith(".TW"):
        return "TW"
    if symbol.endswith(".KS") or symbol.endswith(".KQ"):
        return "KR"
    if symbol.endswith(".DE"):
        return "DE"
    if symbol.endswith(".PA"):
        return "FR"
    if symbol.endswith(".ST"):
        return "SE"
    return "US"


def market_spec(market: str) -> Dict[str, Any]:
    return MARKET_WINDOWS.get(market, MARKET_WINDOWS["US"])


def local_market_time(market: str, now_utc: datetime) -> datetime:
    return now_utc.astimezone(ZoneInfo(market_spec(market)["tz"]))


def market_holiday_dates(cfg: Dict[str, Any], market: str) -> set[str]:
    holidays = cfg.get("market_holidays", {}) if isinstance(cfg.get("market_holidays", {}), dict) else {}
    dates = holidays.get(market, [])
    if not isinstance(dates, list):
        return set()
    return {str(item) for item in dates}


def market_half_days(cfg: Dict[str, Any], market: str) -> Dict[str, Dict[str, Any]]:
    half_days = cfg.get("market_half_days", {}) if isinstance(cfg.get("market_half_days", {}), dict) else {}
    items = half_days.get(market, [])
    if not isinstance(items, list):
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for item in items:
        if isinstance(item, dict) and item.get("date"):
            result[str(item["date"])] = item
        elif isinstance(item, str):
            result[item] = {"date": item, "close": "13:00"}
    return result


def market_half_day(cfg: Dict[str, Any], market: str, local_day: date) -> Optional[Dict[str, Any]]:
    return market_half_days(cfg, market).get(local_day.isoformat())


def market_is_holiday(market: str, now_utc: datetime, cfg: Dict[str, Any]) -> bool:
    local_now = local_market_time(market, now_utc)
    return local_now.date().isoformat() in market_holiday_dates(cfg, market)


def market_session_end(market: str, now_utc: datetime, cfg: Dict[str, Any]) -> dtime:
    spec = market_spec(market)
    local_now = local_market_time(market, now_utc)
    half_day = market_half_day(cfg, market, local_now.date())
    if half_day:
        return parse_hhmm(str(half_day.get("close", "13:00")))
    return spec["end"]


def market_is_in_check_window(market: str, now_utc: datetime, cfg: Optional[Dict[str, Any]] = None) -> bool:
    if os.environ.get("BUTTERFLY_FORCE_MARKET_OPEN", "").lower() in {"1", "true", "yes"}:
        return True
    cfg = cfg or {}
    spec = market_spec(market)
    local_now = now_utc.astimezone(ZoneInfo(spec["tz"]))
    if local_now.weekday() >= 5:
        return False
    if market_is_holiday(market, now_utc, cfg):
        return False
    return spec["start"] <= local_now.time() <= market_session_end(market, now_utc, cfg)


def active_markets_for_tickers(tickers: Dict[str, str], now_utc: datetime, cfg: Dict[str, Any]) -> List[str]:
    """Return configured markets that are currently inside their check window."""
    markets = sorted({market_for_symbol(symbol) for symbol in tickers})
    return [market for market in markets if market_is_in_check_window(market, now_utc, cfg)]


def parse_hhmm(value: str) -> dtime:
    hour, minute = value.split(":", 1)
    return dtime(int(hour), int(minute))


def minutes_since_midnight(t: dtime) -> int:
    return t.hour * 60 + t.minute


def half_day_assessment_time(market: str, now_utc: datetime, cfg: Dict[str, Any], minutes_before_close: int = 30) -> Optional[dtime]:
    local_now = local_market_time(market, now_utc)
    half_day = market_half_day(cfg, market, local_now.date())
    if not half_day:
        return None
    close_time = parse_hhmm(str(half_day.get("close", "13:00")))
    target_minutes = max(0, minutes_since_midnight(close_time) - minutes_before_close)
    return dtime(target_minutes // 60, target_minutes % 60)


def assessment_is_due(target: dtime, local_now: datetime, tolerance_minutes: int) -> bool:
    now_min = minutes_since_midnight(local_now.time())
    target_min = minutes_since_midnight(target)
    return 0 <= now_min - target_min <= tolerance_minutes


def env_truthy(name: str) -> bool:
    return os.environ.get(name, "").lower() in {"1", "true", "yes", "on"}


def run_all_timeframes_every_run(cfg: Optional[Dict[str, Any]] = None) -> bool:
    if env_truthy("BUTTERFLY_RUN_ALL_TIMEFRAMES"):
        return True
    cfg = cfg or {}
    runtime = cfg.get("runtime_optimization", {}) if isinstance(cfg.get("runtime_optimization", {}), dict) else {}
    return bool(runtime.get("run_all_timeframes_every_run", False))


def signal_runs_every_timeframe(signal_cfg: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> bool:
    return bool(signal_cfg.get("run_all_timeframes_every_run", False)) or run_all_timeframes_every_run(cfg)


def active_ema_assessment_label(
    market: str,
    now_utc: datetime,
    ema_cfg: Dict[str, Any],
) -> Optional[str]:
    forced = os.environ.get("BUTTERFLY_FORCE_EMA_ASSESSMENT")
    if forced:
        return forced
    if signal_runs_every_timeframe(ema_cfg):
        return str(ema_cfg.get("continuous_assessment_label", "continuous"))
    """Return assessment label if current exchange-local time is in a window.

    We run the cron at :35 so the completed hourly bar should be available. A
    small tolerance keeps the logic robust if a run starts a few minutes late.
    """
    local_now = local_market_time(market, now_utc)
    if local_now.weekday() >= 5:
        return None
    tolerance = int(ema_cfg.get("assessment_tolerance_minutes", 12))
    assessments = ema_cfg.get("assessment_times_by_market", DEFAULT_EMA_ASSESSMENTS).get(
        market, DEFAULT_EMA_ASSESSMENTS.get(market, [])
    )
    now_min = minutes_since_midnight(local_now.time())
    for assessment in assessments:
        target = parse_hhmm(str(assessment.get("time")))
        target_min = minutes_since_midnight(target)
        if 0 <= now_min - target_min <= tolerance:
            return str(assessment.get("label", assessment.get("time")))
    return None


def daily_rsi_is_due(
    market: str,
    now_utc: datetime,
    rsi_cfg: Dict[str, Any],
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return True only during the once-daily local-market RSI check window."""
    if os.environ.get("BUTTERFLY_FORCE_DAILY_RSI", "").lower() in {"1", "true", "yes"}:
        return True
    cfg = cfg or {}
    if signal_runs_every_timeframe(rsi_cfg, cfg):
        return market_is_in_check_window(market, now_utc, cfg)
    local_now = local_market_time(market, now_utc)
    if local_now.weekday() >= 5:
        return False
    tolerance = int(rsi_cfg.get("daily_check_tolerance_minutes", 12))
    half_day_target = half_day_assessment_time(market, now_utc, cfg)
    if half_day_target and assessment_is_due(half_day_target, local_now, tolerance):
        return True
    checks = rsi_cfg.get("daily_check_times_by_market", DEFAULT_DAILY_RSI_CHECKS).get(
        market, DEFAULT_DAILY_RSI_CHECKS.get(market, [])
    )
    now_min = minutes_since_midnight(local_now.time())
    for check in checks:
        target = parse_hhmm(str(check.get("time")))
        target_min = minutes_since_midnight(target)
        if 0 <= now_min - target_min <= tolerance:
            return True
    return False


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default
    except Exception as exc:
        print(f"Butterfly config/state error reading {path}: {exc}", file=sys.stderr)
        return default


def save_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
    tmp.replace(path)


def normalize_earnings_symbol(symbol: str) -> str:
    """Normalize local ticker syntax to Nasdaq earnings calendar symbols."""
    return str(symbol).upper().split(".")[0].replace("-", ".")


def nasdaq_time_label(raw: Any) -> str:
    value = str(raw or "").replace("time-", "").replace("-", " ").strip()
    if not value or value == "not supplied":
        return "time not supplied"
    return value


def format_earnings_date(value: date) -> str:
    return value.strftime("%a %b %-d") if os.name != "nt" else value.strftime("%a %b %#d")


def fetch_nasdaq_earnings_calendar(
    start_date: date,
    lookahead_days: int,
    timeout_seconds: float = 8.0,
) -> Dict[str, Dict[str, Any]]:
    """Fetch upcoming earnings from Nasdaq's public calendar endpoint.

    Returns one nearest event per symbol. Failures deliberately return a partial
    map so alert delivery is never blocked by earnings-calendar availability.
    """
    events: Dict[str, Dict[str, Any]] = {}
    days = max(1, min(int(lookahead_days), 14))
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Origin": "https://www.nasdaq.com",
        "Referer": "https://www.nasdaq.com/",
    }
    for offset in range(days):
        day = start_date + timedelta(days=offset)
        url = f"https://api.nasdaq.com/api/calendar/earnings?date={day.isoformat()}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
        rows = ((payload.get("data") or {}).get("rows") or []) if isinstance(payload, dict) else []
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = normalize_earnings_symbol(row.get("symbol") or "")
            if not symbol or symbol in events:
                continue
            eps = str(row.get("epsForecast") or "").strip()
            fiscal_q = str(row.get("fiscalQuarterEnding") or "").strip()
            parts = [format_earnings_date(day), nasdaq_time_label(row.get("time"))]
            if eps:
                parts.append(f"EPS est {eps}")
            if fiscal_q:
                parts.append(fiscal_q)
            events[symbol] = {
                "date": day.isoformat(),
                "symbol": symbol,
                "name": row.get("name"),
                "time": row.get("time"),
                "epsForecast": eps,
                "fiscalQuarterEnding": fiscal_q,
                "earnings_line": "🗓️ Earnings " + " · ".join(parts),
            }
    return events


def attach_upcoming_earnings(
    messages: List[Dict[str, Any]],
    cfg: Dict[str, Any],
    now_dt: datetime,
) -> List[Dict[str, Any]]:
    earnings_cfg = cfg.get("earnings_calendar", {}) if isinstance(cfg.get("earnings_calendar", {}), dict) else {}
    if earnings_cfg.get("enabled", True) is False or not messages:
        return messages
    symbols = {normalize_earnings_symbol(row.get("symbol") or "") for row in messages if row.get("symbol")}
    if not symbols:
        return messages
    lookahead_days = int(earnings_cfg.get("lookahead_days", 7))
    timeout_seconds = float(earnings_cfg.get("timeout_seconds", cfg.get("fetch_timeout_seconds", 8.0)))
    us_today = now_dt.astimezone(ZoneInfo("America/New_York")).date()
    calendar = fetch_nasdaq_earnings_calendar(us_today, lookahead_days, timeout_seconds)
    if not calendar:
        return messages
    enriched: List[Dict[str, Any]] = []
    for row in messages:
        item = dict(row)
        event = calendar.get(normalize_earnings_symbol(item.get("symbol") or ""))
        if event:
            item["earnings"] = event
            item["earnings_line"] = str(event.get("earnings_line") or "")
        enriched.append(item)
    return enriched


def historical_cutoff_utc() -> Optional[datetime]:
    """Return the explicit replay cutoff, if one was supplied by an isolated runner."""
    raw = os.environ.get("BUTTERFLY_HISTORICAL_END_UTC", "").strip()
    if not raw:
        return None
    value = raw.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("BUTTERFLY_HISTORICAL_END_UTC must include a UTC offset")
    return parsed.astimezone(timezone.utc)


def range_lookback_days(range_: str) -> int:
    """Translate the monitor's Yahoo range vocabulary for end-bounded replays."""
    value = str(range_).strip().lower()
    if value.endswith("d") and value[:-1].isdigit():
        return int(value[:-1])
    if value.endswith("mo") and value[:-2].isdigit():
        return int(value[:-2]) * 31
    if value.endswith("y") and value[:-1].isdigit():
        return int(value[:-1]) * 366
    return 60


def yahoo_chart_url(encoded_symbol: str, interval: str, range_: str) -> str:
    """Build a chart URL; replay mode is provider-end-bounded and no-lookahead."""
    cutoff = historical_cutoff_utc()
    if cutoff is None:
        params = {"interval": interval, "range": range_, "includePrePost": "false"}
    else:
        end_epoch = int(cutoff.timestamp())
        start_epoch = int((cutoff - timedelta(days=range_lookback_days(range_))).timestamp())
        params = {
            "interval": interval,
            "period1": str(start_epoch),
            "period2": str(end_epoch),
            "includePrePost": "false",
        }
    return f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded_symbol}?{urllib.parse.urlencode(params)}"


def fetch_chart(symbol: str, interval: str, range_: str, min_bars: int = 15, timeout_seconds: float = 8.0) -> Tuple[List[int], List[float], List[float]]:
    if str(interval) == "4h":
        timestamps, closes, highs, lows, volumes = fetch_chart_ohlcv(symbol, "4h", range_, min_bars, timeout_seconds)
        return timestamps, closes, volumes
    encoded = urllib.parse.quote(symbol, safe="")
    url = yahoo_chart_url(encoded, interval, range_)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    result = payload.get("chart", {}).get("result") or []
    if not result:
        err = payload.get("chart", {}).get("error")
        raise RuntimeError(f"no chart result: {err}")
    r0 = result[0]
    timestamps = r0.get("timestamp") or []
    quote = (((r0.get("indicators") or {}).get("quote") or [{}])[0])
    closes = quote.get("close") or []
    raw_volumes = quote.get("volume") or []
    pairs = []
    cutoff = historical_cutoff_utc()
    cutoff_epoch = int(cutoff.timestamp()) if cutoff is not None else None
    for idx, (ts, close) in enumerate(zip(timestamps, closes)):
        if cutoff_epoch is not None and int(ts) > cutoff_epoch:
            continue
        if close is None or not math.isfinite(float(close)):
            continue
        volume = raw_volumes[idx] if idx < len(raw_volumes) else 0
        if volume is None or not math.isfinite(float(volume)):
            volume = 0
        pairs.append((int(ts), float(close), float(volume)))
    if len(pairs) < min_bars:
        raise RuntimeError(f"insufficient bars: {len(pairs)} < {min_bars}")
    return [p[0] for p in pairs], [p[1] for p in pairs], [p[2] for p in pairs]


def fetch_chart_ohlcv(
    symbol: str, interval: str, range_: str, min_bars: int = 15, timeout_seconds: float = 8.0
) -> Tuple[List[int], List[float], List[float], List[float], List[float]]:
    """Fetch Yahoo chart data with high/low values for touch-style signals."""
    if str(interval) == "4h":
        source_min_bars = max(min_bars * 4, 900)
        raw = fetch_chart_ohlcv(symbol, "1h", range_, source_min_bars, timeout_seconds)
        timestamps, closes, highs, lows, volumes = resample_ohlcv_to_4h(*raw)
        if len(closes) < min_bars:
            raise RuntimeError(f"insufficient 4h bars after resample: {len(closes)} < {min_bars}")
        return timestamps, closes, highs, lows, volumes
    encoded = urllib.parse.quote(symbol, safe="")
    url = yahoo_chart_url(encoded, interval, range_)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    result = payload.get("chart", {}).get("result") or []
    if not result:
        err = payload.get("chart", {}).get("error")
        raise RuntimeError(f"no chart result: {err}")
    r0 = result[0]
    timestamps = r0.get("timestamp") or []
    quote = (((r0.get("indicators") or {}).get("quote") or [{}])[0])
    closes = quote.get("close") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    raw_volumes = quote.get("volume") or []
    pairs = []
    cutoff = historical_cutoff_utc()
    cutoff_epoch = int(cutoff.timestamp()) if cutoff is not None else None
    for idx, (ts, close) in enumerate(zip(timestamps, closes)):
        if cutoff_epoch is not None and int(ts) > cutoff_epoch:
            continue
        if close is None or not math.isfinite(float(close)):
            continue
        high = highs[idx] if idx < len(highs) else close
        low = lows[idx] if idx < len(lows) else close
        volume = raw_volumes[idx] if idx < len(raw_volumes) else 0
        if high is None or not math.isfinite(float(high)):
            high = close
        if low is None or not math.isfinite(float(low)):
            low = close
        if volume is None or not math.isfinite(float(volume)):
            volume = 0
        pairs.append((int(ts), float(close), float(high), float(low), float(volume)))
    if len(pairs) < min_bars:
        raise RuntimeError(f"insufficient bars: {len(pairs)} < {min_bars}")
    return [p[0] for p in pairs], [p[1] for p in pairs], [p[2] for p in pairs], [p[3] for p in pairs], [p[4] for p in pairs]


def write_config_json(cfg: Dict[str, Any]) -> None:
    tmp = CONFIG_PATH.with_suffix(CONFIG_PATH.suffix + ".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n")
    tmp.replace(CONFIG_PATH)


def auto_promote_prospective_listings(cfg: Dict[str, Any]) -> List[str]:
    """Promote prospective IPO/ADR tickers once Yahoo serves enough daily bars."""
    promotion_cfg = cfg.get("prospective_listing_promotion", {})
    if not isinstance(promotion_cfg, dict):
        promotion_cfg = {}
    if promotion_cfg.get("enabled", True) is False:
        return []
    prospective = cfg.get("prospective_listings", {})
    if not isinstance(prospective, dict) or not prospective:
        return []

    min_bars = max(1, int(promotion_cfg.get("min_daily_bars", 5)))
    timeout_seconds = float(cfg.get("fetch_timeout_seconds", 8.0))
    categories = cfg.setdefault("categories", {})
    if not isinstance(categories, dict):
        return []

    promoted: List[str] = []
    for raw_symbol, raw_meta in list(prospective.items()):
        symbol = str(raw_symbol).upper()
        meta = raw_meta if isinstance(raw_meta, dict) else {"name": str(raw_meta)}
        sector = str(meta.get("sector") or "Core Watchlist")
        name = str(meta.get("name") or symbol)
        try:
            timestamps, closes, volumes = fetch_chart(symbol, "1d", "1mo", min_bars, timeout_seconds)
        except Exception:
            continue
        if len(closes) < min_bars:
            continue

        if sector == "Core Watchlist":
            tickers = cfg.setdefault("tickers", {})
            if isinstance(tickers, dict):
                tickers[symbol] = name
        else:
            members = categories.setdefault(sector, {})
            if isinstance(members, dict):
                members[symbol] = name
            elif isinstance(members, list):
                members.append(symbol)
        prospective.pop(raw_symbol, None)
        promoted.append(
            f"🦋 Butterfly: {symbol} is live on Yahoo with {len(closes)} daily bars and has been promoted to active monitoring."
        )

    if promoted:
        write_config_json(cfg)
    return promoted


def rsi_wilder_series(closes: List[float], period: int = 14) -> List[Optional[float]]:
    if len(closes) < period + 1:
        raise ValueError("not enough closes")
    values: List[Optional[float]] = [None] * len(closes)
    gains: List[float] = []
    losses: List[float] = []
    for i in range(1, period + 1):
        delta = closes[i] - closes[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    values[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + (avg_gain / avg_loss)))
    for i in range(period + 1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = ((avg_gain * (period - 1)) + gain) / period
        avg_loss = ((avg_loss * (period - 1)) + loss) / period
        values[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + (avg_gain / avg_loss)))
    return values


def rsi_wilder(closes: List[float], period: int = 14) -> float:
    values = rsi_wilder_series(closes, period)
    latest = next((value for value in reversed(values) if value is not None), None)
    if latest is None:
        raise ValueError("not enough closes")
    return float(latest)


def relative_rsi_cfg(cfg: Dict[str, Any]) -> Dict[str, Any]:
    signals = cfg.get("signals", {}) if isinstance(cfg.get("signals", {}), dict) else {}
    rsi_cfg = signals.get("rsi", {}) if isinstance(signals.get("rsi", {}), dict) else {}
    rel = rsi_cfg.get("relative_spy", {}) if isinstance(rsi_cfg.get("relative_spy", {}), dict) else {}
    return rel


def relative_rsi_enabled(cfg: Dict[str, Any]) -> bool:
    return bool(relative_rsi_cfg(cfg).get("enabled", True))


def relative_rsi_benchmark_symbol(cfg: Dict[str, Any]) -> str:
    return str(relative_rsi_cfg(cfg).get("benchmark", "SPY") or "SPY").upper()


def relative_rsi_extra_benchmark_symbols(cfg: Dict[str, Any]) -> List[str]:
    rel = relative_rsi_cfg(cfg)
    primary = relative_rsi_benchmark_symbol(cfg)
    raw = rel.get("extra_benchmarks", rel.get("display_benchmarks", []))
    if not isinstance(raw, list):
        raw = [raw]
    symbols: List[str] = []
    for item in raw:
        symbol = str(item or "").upper().strip()
        if symbol and symbol != primary and symbol not in symbols:
            symbols.append(symbol)
    return symbols


def relative_rsi_text(tf: str, symbol_rsi: Optional[float], benchmark_symbol: str, benchmark_rsi: Optional[float]) -> str:
    label = str(tf)
    if symbol_rsi is None or benchmark_rsi is None:
        return f"RSI vs {benchmark_symbol}: ⚠️ {label} unavailable"
    spread = float(symbol_rsi) - float(benchmark_rsi)
    op = ">" if spread > 0 else "≤"
    icon = "✅" if spread > 0 else "⚠️"
    return f"{icon} {label} vs {benchmark_symbol}: {symbol_rsi:.1f} {op} {benchmark_rsi:.1f} ({spread:+.1f})"


def attach_relative_rsi(
    row: Optional[Dict[str, Any]],
    tf: str,
    closes: List[float],
    benchmark_rsi_by_tf: Dict[str, Optional[float]],
    cfg: Dict[str, Any],
    period: int = 14,
    extra_benchmark_rsi_by_symbol_tf: Optional[Dict[str, Dict[str, Optional[float]]]] = None,
) -> Optional[Dict[str, Any]]:
    if not row or not relative_rsi_enabled(cfg):
        return row
    benchmark_symbol = relative_rsi_benchmark_symbol(cfg)
    symbol_rsi: Optional[float]
    try:
        symbol_rsi = rsi_wilder(closes, period)
    except Exception:
        symbol_rsi = None
    benchmark_rsi = benchmark_rsi_by_tf.get(tf)
    spread = (float(symbol_rsi) - float(benchmark_rsi)) if symbol_rsi is not None and benchmark_rsi is not None else None
    row["timeframe"] = tf
    row["relative_rsi_benchmark"] = benchmark_symbol
    row["relative_rsi"] = round(float(symbol_rsi), 2) if symbol_rsi is not None else None
    row["relative_rsi_benchmark_value"] = round(float(benchmark_rsi), 2) if benchmark_rsi is not None else None
    row["relative_rsi_spread"] = round(float(spread), 2) if spread is not None else None
    row["relative_rsi_pass"] = bool(spread is not None and spread > 0)
    comparisons: Dict[str, Dict[str, Any]] = {
        benchmark_symbol: {
            "symbol_rsi": row["relative_rsi"],
            "benchmark_rsi": row["relative_rsi_benchmark_value"],
            "spread": row["relative_rsi_spread"],
            "pass": row["relative_rsi_pass"],
        }
    }
    lines = [relative_rsi_text(tf, symbol_rsi, benchmark_symbol, benchmark_rsi)]
    for extra_symbol, extra_by_tf in (extra_benchmark_rsi_by_symbol_tf or {}).items():
        extra_rsi = extra_by_tf.get(tf)
        extra_spread = (float(symbol_rsi) - float(extra_rsi)) if symbol_rsi is not None and extra_rsi is not None else None
        comparisons[str(extra_symbol).upper()] = {
            "symbol_rsi": round(float(symbol_rsi), 2) if symbol_rsi is not None else None,
            "benchmark_rsi": round(float(extra_rsi), 2) if extra_rsi is not None else None,
            "spread": round(float(extra_spread), 2) if extra_spread is not None else None,
            "pass": bool(extra_spread is not None and extra_spread > 0),
        }
        lines.append(relative_rsi_text(tf, symbol_rsi, str(extra_symbol).upper(), extra_rsi))
    row["relative_rsi_comparisons"] = comparisons
    row["relative_rsi_line"] = " | ".join(lines)
    return row


def filter_relative_rsi_gate(messages: List[Dict[str, Any]], cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Apply SPY-relative RSI as a hard gate for Non-Top-50 only.

    Top-50 names remain alertable either way, but retain the pass/fail metadata
    for ranking and display. Non-Top-50 rows must have RSI > benchmark RSI on
    the same timeframe as the triggering check.
    """
    if not relative_rsi_enabled(cfg):
        return messages
    kept: List[Dict[str, Any]] = []
    for row in messages:
        symbol = str(row.get("symbol") or "").upper()
        if is_high_liquidity_us_symbol(symbol, cfg):
            kept.append(row)
            continue
        if bool(row.get("relative_rsi_pass", False)):
            kept.append(row)
    return kept


def collect_relative_rsi_specs(
    cfg: Dict[str, Any],
    rsi_cfg: Dict[str, Any],
    ema_cfg: Dict[str, Any],
    monthly_touch_cfg: Dict[str, Any],
    volume_cfg: Dict[str, Any],
    base_specs: Dict[str, Dict[str, Any]],
    strength_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    specs: Dict[str, Dict[str, Any]] = {k: dict(v) for k, v in base_specs.items()}
    for tf, spec in rsi_progression_timeframe_specs(rsi_cfg).items():
        specs.setdefault(tf, dict(spec))
    for spec in ema_timeframe_specs(ema_cfg):
        tf = str(spec.get("id") or spec.get("interval"))
        specs.setdefault(tf, {"interval": spec.get("interval", tf), "range": spec.get("range", "60d"), "label": spec.get("label", tf), "min_bars": 200})
        specs[tf]["min_bars"] = max(int(specs[tf].get("min_bars", 60)), 200)
    for tf, spec in ema_touch_timeframe_specs(monthly_touch_cfg).items():
        specs.setdefault(tf, dict(spec))
    if strength_cfg and bool(strength_cfg.get("enabled", False)):
        for tf, spec in ma_strength_timeframe_specs(strength_cfg).items():
            specs.setdefault(tf, dict(spec))
            specs[tf]["min_bars"] = max(int(specs[tf].get("min_bars", 60)), int(spec.get("min_bars", 220)))
    raw_volume_tfs = volume_cfg.get("timeframes", ["1h", "1d"])
    if not isinstance(raw_volume_tfs, list):
        raw_volume_tfs = [raw_volume_tfs]
    for tf in raw_volume_tfs:
        tf = str(tf)
        if tf in base_specs:
            specs.setdefault(tf, dict(base_specs[tf]))
    for tf, spec in specs.items():
        spec["min_bars"] = max(int(spec.get("min_bars", 60)), 20)
    return specs


def build_relative_rsi_benchmark_map(
    cfg: Dict[str, Any],
    rsi_cfg: Dict[str, Any],
    ema_cfg: Dict[str, Any],
    monthly_touch_cfg: Dict[str, Any],
    volume_cfg: Dict[str, Any],
    base_specs: Dict[str, Dict[str, Any]],
    timeout_seconds: float,
    strength_cfg: Optional[Dict[str, Any]] = None,
    benchmark_symbol_override: Optional[str] = None,
) -> Tuple[Dict[str, Optional[float]], List[str]]:
    if not relative_rsi_enabled(cfg):
        return {}, []
    benchmark_symbol = str(benchmark_symbol_override or relative_rsi_benchmark_symbol(cfg)).upper()
    period = max(2, int(rsi_cfg.get("period", 14)))
    result: Dict[str, Optional[float]] = {}
    errors: List[str] = []
    for tf, spec in collect_relative_rsi_specs(cfg, rsi_cfg, ema_cfg, monthly_touch_cfg, volume_cfg, base_specs, strength_cfg).items():
        try:
            _timestamps, closes, _volumes = fetch_chart(
                benchmark_symbol,
                str(spec.get("interval") or tf),
                str(spec.get("range") or "1y"),
                max(20, period + 2),
                timeout_seconds,
            )
            result[tf] = round(rsi_wilder(closes, period), 2)
        except Exception as exc:
            result[tf] = None
            errors.append(f"{benchmark_symbol} relative RSI {tf}: {exc}")
    return result, errors


def rsi_progression_timeframe_specs(rsi_cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    progression = rsi_cfg.get("progression", {}) if isinstance(rsi_cfg.get("progression", {}), dict) else {}
    defaults = {
        "30m": {"interval": "30m", "range": "60d", "label": "30-minute", "min_bars": 60},
        "1h": {"interval": "1h", "range": "60d", "label": "1-hour", "min_bars": 60},
        "4h": {"interval": "4h", "range": "1y", "label": "4-hour", "min_bars": 60},
        "1d": {"interval": "1d", "range": "1y", "label": "daily", "min_bars": 60},
        "1w": {"interval": "1wk", "range": "5y", "label": "weekly", "min_bars": 60},
        "1m": {"interval": "1mo", "range": "10y", "label": "monthly", "min_bars": 60},
    }
    raw_timeframes = progression.get("timeframes", ["30m", "1h", "4h", "1d", "1w", "1m"])
    if not isinstance(raw_timeframes, list):
        raw_timeframes = [raw_timeframes]
    specs: Dict[str, Dict[str, Any]] = {}
    for item in raw_timeframes:
        if isinstance(item, dict):
            tf_id = str(item.get("id") or item.get("timeframe") or item.get("interval") or "1h")
            base = defaults.get(tf_id, {})
            specs[tf_id] = {
                "interval": str(item.get("interval") or base.get("interval") or tf_id),
                "range": str(item.get("range") or base.get("range") or "1y"),
                "label": str(item.get("label") or base.get("label") or tf_id),
                "min_bars": int(item.get("min_bars") or base.get("min_bars") or 60),
            }
        else:
            tf_id = str(item)
            if tf_id not in defaults:
                continue
            specs[tf_id] = defaults[tf_id]
    return specs


def evaluate_rsi_progression_signal(
    symbol: str,
    name: str,
    tf: str,
    spec: Dict[str, Any],
    timestamps: List[int],
    closes: List[float],
    rsi_cfg: Dict[str, Any],
    rec: Dict[str, Any],
    now: str,
) -> Optional[Dict[str, Any]]:
    progression = rsi_cfg.get("progression", {}) if isinstance(rsi_cfg.get("progression", {}), dict) else {}
    period = max(2, int(rsi_cfg.get("period", 14)))
    base_level = float(progression.get("base_level", 30.0))
    reclaim_level = float(progression.get("reclaim_level", base_level))
    trend_bars = max(2, int(progression.get("trend_bars", 3)))
    lookback_bars = max(trend_bars, int(progression.get("lookback_bars", 8)))
    reset_below = float(progression.get("reset_below", base_level - 2.0))
    reset_above = progression.get("reset_above")
    values = rsi_wilder_series(closes, period)
    indexed = [(idx, value) for idx, value in enumerate(values) if value is not None]
    if len(indexed) < lookback_bars:
        raise RuntimeError(f"not enough RSI values for {tf} progression")
    latest_idx, latest = indexed[-1]
    recent = [float(value) for _, value in indexed[-lookback_bars:]]
    tail = recent[-trend_bars:]
    recently_at_or_below_base = min(recent) <= base_level
    trend_rising = all(tail[i] > tail[i - 1] for i in range(1, len(tail)))
    reclaimed = latest >= reclaim_level
    trigger = recently_at_or_below_base and trend_rising and reclaimed
    bar_time = timestamps[latest_idx]
    price = closes[latest_idx]
    rec.update({
        "last_rsi": round(float(latest), 2),
        "last_price": round(float(price), 4),
        "last_bar_utc": fmt_time(bar_time),
        "last_checked_utc": now,
        "last_conditions": {
            "recently_at_or_below_base": recently_at_or_below_base,
            "trend_rising": trend_rising,
            "reclaimed_level": reclaimed,
        },
        "last_recent_rsi": [round(v, 2) for v in recent],
        "error": None,
    })
    if trigger:
        if not bool(rec.get("active", False)):
            rec["active"] = True
            display_name, sector = display_name_and_sector(name)
            path = " → ".join(f"{v:.1f}" for v in tail)
            return {
                "sector": sector,
                "symbol": symbol,
                "display_name": display_name,
                "signal": "RSI",
                "timeframe": tf,
                "rsi_progression": True,
                "price": price,
                "rsi": latest,
                "ema_spread": None,
                "ema_spread_pct": None,
                "volume_ratio": None,
                "rsi_line": f"RSI: ✅ {spec['label']} RSI progressing upward from {base_level:.0f} — {path}",
                "ema_line": None,
                "volume_line": None,
                "detail_line": f"Price: {price:.2f} | Bar: {fmt_time(bar_time)}",
            }
    elif latest <= reset_below or (reset_above is not None and latest >= float(reset_above)):
        rec["active"] = False
        rec.pop("triggered_at_utc", None)
    return None


def ema_series(closes: List[float], period: int) -> List[Optional[float]]:
    if len(closes) < period:
        raise ValueError(f"not enough closes for EMA({period})")
    values: List[Optional[float]] = [None] * len(closes)
    seed = sum(closes[:period]) / period
    values[period - 1] = seed
    multiplier = 2.0 / (period + 1.0)
    prev = seed
    for idx in range(period, len(closes)):
        prev = (closes[idx] - prev) * multiplier + prev
        values[idx] = prev
    return values


def sma_series(closes: List[float], period: int) -> List[Optional[float]]:
    if len(closes) < period:
        raise ValueError(f"not enough closes for SMA({period})")
    values: List[Optional[float]] = [None] * len(closes)
    window_sum = sum(closes[:period])
    values[period - 1] = window_sum / period
    for idx in range(period, len(closes)):
        window_sum += closes[idx] - closes[idx - period]
        values[idx] = window_sum / period
    return values


def fmt_time(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def configured_exclusions(cfg: Dict[str, Any]) -> set[str]:
    """Return the durable active-universe exclusions."""
    excluded: set[str] = set()
    for key in ("inactive_symbols", "excluded_symbols"):
        raw = cfg.get(key, {})
        values = raw.keys() if isinstance(raw, dict) else raw if isinstance(raw, list) else []
        excluded.update(str(symbol).upper().strip() for symbol in values if str(symbol).strip())
    return excluded


def normalize_tickers(cfg: Dict[str, Any]) -> Dict[str, str]:
    normalized: Dict[str, str] = {}
    tickers = cfg.get("tickers", {})
    if isinstance(tickers, list):
        normalized.update({str(t).upper(): str(t).upper() for t in tickers})
    elif isinstance(tickers, dict):
        normalized.update({str(k).upper(): str(v) for k, v in tickers.items()})

    categories = cfg.get("categories", {})
    if isinstance(categories, dict):
        for category, members in categories.items():
            if isinstance(members, list):
                for symbol in members:
                    normalized[str(symbol).upper()] = f"{str(symbol).upper()} [{category}]"
            elif isinstance(members, dict):
                for symbol, name in members.items():
                    symbol_key = str(symbol).upper()
                    # Generated broad-universe categories should not overwrite a
                    # manually curated/thematic category for the same ticker.
                    if symbol_key in normalized and str(category).startswith("Russell 3000 / "):
                        continue
                    normalized[symbol_key] = f"{name} [{category}]"
    excluded = configured_exclusions(cfg)
    return {symbol: name for symbol, name in normalized.items() if symbol not in excluded}


def display_name_and_sector(name: str) -> Tuple[str, str]:
    """Split names like 'Adobe [Software & Cloud]' into display + sector."""
    text = str(name)
    if text.endswith("]") and " [" in text:
        display, sector = text.rsplit(" [", 1)
        return display, sector[:-1] or "Uncategorised"
    return text, "Core Watchlist"


def is_generated_sector(sector: str, cfg: Dict[str, Any]) -> bool:
    """Return whether a category belongs to a generated broad universe."""
    opt_cfg = cfg.get("runtime_optimization", {}) if isinstance(cfg.get("runtime_optimization", {}), dict) else {}
    exact = opt_cfg.get("generated_categories", ["Russell 3000"])
    if not isinstance(exact, list):
        exact = [exact]
    prefixes = opt_cfg.get("generated_category_prefixes", ["Russell 3000 / "])
    if not isinstance(prefixes, list):
        prefixes = [prefixes]
    sector_text = str(sector)
    return sector_text in {str(item) for item in exact} or any(sector_text.startswith(str(prefix)) for prefix in prefixes)


def alert_sector_label(sector: str) -> str:
    """Strip generated-universe prefixes from user-facing sector headers."""
    text = str(sector)
    prefix = "Russell 3000 / "
    if text.startswith(prefix):
        return text[len(prefix):] or "Uncategorised"
    return text


def stable_symbol_shard(symbol: str, shard_count: int) -> int:
    """Return a stable shard number for a symbol independent of Python hash seed."""
    if shard_count <= 1:
        return 0
    digest = hashlib.sha1(symbol.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % shard_count


def symbol_is_near_trigger(symbol: str, alerts_state: Dict[str, Any], cfg: Dict[str, Any]) -> bool:
    """Use persisted lightweight metrics to keep near-trigger symbols on every run.

    This preserves sensitivity for names already close to an alert while allowing
    the broad generated universe to rotate through cheaper background shards.
    """
    opt_cfg = cfg.get("runtime_optimization", {}) if isinstance(cfg.get("runtime_optimization", {}), dict) else {}
    near_cfg = opt_cfg.get("near_trigger", {}) if isinstance(opt_cfg.get("near_trigger", {}), dict) else {}
    if bool(near_cfg.get("enabled", True)) is False:
        return False

    signals = cfg.get("signals", {}) if isinstance(cfg.get("signals", {}), dict) else {}
    rsi_cfg = signals.get("rsi", {}) if isinstance(signals.get("rsi", {}), dict) else {}
    ema_cfg = signals.get("ema", {}) if isinstance(signals.get("ema", {}), dict) else {}
    monthly_cfg = signals.get("monthly_ema_touch", {}) if isinstance(signals.get("monthly_ema_touch", {}), dict) else {}
    volume_cfg = signals.get("volume", {}) if isinstance(signals.get("volume", {}), dict) else {}

    rsi_near = float(near_cfg.get("rsi_at_or_below", max(float(rsi_cfg.get("reset_above", 28.0)) + 5.0, 35.0)))
    ema_near = float(near_cfg.get("ema_spread_pct_at_or_below", float(ema_cfg.get("reset_spread_pct", 4.23)) + 1.0))
    monthly_near = float(near_cfg.get("monthly_ema_distance_pct_at_or_below", float(monthly_cfg.get("reset_distance_pct", 2.0)) + 1.0))
    volume_near = float(near_cfg.get("relative_volume_at_or_above", max(1.0, float(volume_cfg.get("reset_relative_volume_below", 1.2)))))

    prefix = f"{symbol}|"
    for key, rec in alerts_state.items():
        if not isinstance(rec, dict) or not str(key).startswith(prefix):
            continue
        if rec.get("active") is True:
            return True
        try:
            if rec.get("last_rsi") is not None and float(rec["last_rsi"]) <= rsi_near:
                return True
            if rec.get("last_ema_spread_pct") is not None and float(rec["last_ema_spread_pct"]) <= ema_near:
                return True
            if rec.get("last_touch_distance_pct") is not None and float(rec["last_touch_distance_pct"]) <= monthly_near:
                return True
            if rec.get("last_relative_volume") is not None and float(rec["last_relative_volume"]) >= volume_near:
                return True
        except (TypeError, ValueError):
            continue
    return False


def optimized_ticker_selection(
    tickers: Dict[str, str],
    cfg: Dict[str, Any],
    alerts_state: Dict[str, Any],
    now_dt: datetime,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Return the complete active Butterfly List for every scheduled run.

    Runtime protection is handled by bounded worker batches and cooldowns below,
    never by omitting or rotating symbols.  This preserves a complete, comparable
    opportunity set before the Top-12 ranking is calculated.
    """
    opt_cfg = cfg.get("runtime_optimization", {}) if isinstance(cfg.get("runtime_optimization", {}), dict) else {}
    return tickers, {
        "enabled": bool(opt_cfg.get("enabled", False)),
        "strategy": str(opt_cfg.get("strategy", "full_list_cooldown")),
        "full_list_every_run": True,
        "selected": len(tickers),
        "total": len(tickers),
        "batch_size": max(1, int(opt_cfg.get("batch_size", len(tickers) or 1))),
        "batch_cooldown_seconds": max(0.0, float(opt_cfg.get("batch_cooldown_seconds", 0.0))),
    }


def rsi_requires_companion(rsi_cfg: Dict[str, Any]) -> bool:
    """When true, RSI may appear only inside EMA/Volume confluence alerts."""
    return bool(rsi_cfg.get("require_companion_signal", False))


def filter_rsi_without_companion(messages: List[Dict[str, Any]], rsi_cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Suppress RSI-only opportunities when confluence gating is enabled."""
    if not rsi_requires_companion(rsi_cfg):
        return messages
    companion_symbols = {
        str(row.get("symbol"))
        for row in messages
        if str(row.get("signal")) in {"EMA", "VOLUME", "STRENGTH"}
    }
    progression_cfg = rsi_cfg.get("progression", {}) if isinstance(rsi_cfg.get("progression", {}), dict) else {}
    progression_requires_companion = bool(progression_cfg.get("require_companion_signal", False))
    return [
        row for row in messages
        if str(row.get("signal")) != "RSI"
        or str(row.get("symbol")) in companion_symbols
        or (bool(row.get("rsi_progression")) and not progression_requires_companion)
    ]


def row_counts_toward_confluence(row: Dict[str, Any], cfg: Dict[str, Any]) -> bool:
    if bool(row.get("shadow_only", False)):
        return False
    if row.get("counts_toward_confluence") is not None:
        return bool(row.get("counts_toward_confluence"))
    return True


def alert_key_counts_toward_confluence(key: str, cfg: Dict[str, Any]) -> bool:
    """Whether a persisted active check may qualify/rank an opportunity."""
    parts = str(key).split("|")
    kind = parts[1] if len(parts) > 1 else ""
    if kind == "MA_STRENGTH":
        signals = cfg.get("signals", {}) if isinstance(cfg.get("signals", {}), dict) else {}
        strength_cfg = signals.get("moving_average_strength", {}) if isinstance(signals.get("moving_average_strength", {}), dict) else {}
        return bool(strength_cfg.get("counts_toward_confluence", True))
    return True


def filter_min_passing_elements(messages: List[Dict[str, Any]], cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Keep only tickers with the configured minimum number of scoring checks."""
    minimum = max(1, int(cfg.get("min_passing_elements_per_opportunity", 1)))
    if minimum <= 1:
        return messages
    counts: Dict[str, int] = {}
    for row in messages:
        if not row_counts_toward_confluence(row, cfg):
            continue
        symbol = str(row.get("symbol"))
        counts[symbol] = counts.get(symbol, 0) + 1
    return [row for row in messages if counts.get(str(row.get("symbol")), 0) >= minimum]



def expected_history_gap(exc: Exception) -> bool:
    """Return True for benign insufficient-history cases, not transport/data failures."""
    text = str(exc).lower()
    return (
        ("insufficient" in text and "bars" in text)
        or "not enough bars" in text
        or "not enough closes for sma" in text
        or "latest ema value missing" in text
        or "prior ema value missing" in text
    )


def record_check_exception(
    rec: Dict[str, Any],
    errors: List[str],
    now: str,
    label: str,
    exc: Exception,
) -> None:
    if expected_history_gap(exc):
        rec.update({
            "last_checked_utc": now,
            "last_skipped_utc": now,
            "skip_reason": f"insufficient history for {label}: {exc}",
            "error": None,
        })
    else:
        rec.update({"last_checked_utc": now, "error": str(exc)})
        errors.append(f"{label}: {exc}")



def build_sector_outcomes(
    selected_tickers: Dict[str, str],
    alerts_state: Dict[str, Any],
    now: str,
    cfg: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Return one compact outcome row per selected sector/category.

    This is the sector dashboard layer: every selected ticker is counted under
    its user-facing sector, while pass/eligible counts come from active checks
    recorded during this run.
    """
    symbol_sector: Dict[str, str] = {}
    sectors: Dict[str, Dict[str, Any]] = {}
    for symbol, name in selected_tickers.items():
        _, raw_sector = display_name_and_sector(name)
        sector = alert_sector_label(raw_sector)
        symbol_sector[symbol] = sector
        row = sectors.setdefault(sector, {
            "sector": sector,
            "scanned_symbols": 0,
            "passed_checks": 0,
            "passed_symbols": 0,
            "eligible_count": 0,
            "passed_by_test": {},
            "top_symbols": [],
        })
        row["scanned_symbols"] += 1

    minimum = max(1, int(cfg.get("min_passing_elements_per_opportunity", 1)))
    symbol_counts: Dict[str, int] = {}
    symbol_tests: Dict[str, Dict[str, int]] = {}
    for key, rec in alerts_state.items():
        if not isinstance(rec, dict):
            continue
        if rec.get("last_checked_utc") != now or rec.get("last_skipped_utc") == now:
            continue
        if rec.get("error") or not bool(rec.get("active", False)):
            continue
        symbol, _tf, label = parse_alert_key_for_summary(key)
        if symbol not in symbol_sector:
            continue
        countable = alert_key_counts_toward_confluence(key, cfg)
        if countable:
            symbol_counts[symbol] = symbol_counts.get(symbol, 0) + 1
        tests = symbol_tests.setdefault(symbol, {})
        tests[label] = tests.get(label, 0) + 1

    for symbol, count in symbol_counts.items():
        sector = symbol_sector.get(symbol)
        if not sector:
            continue
        row = sectors.setdefault(sector, {
            "sector": sector,
            "scanned_symbols": 0,
            "passed_checks": 0,
            "passed_symbols": 0,
            "eligible_count": 0,
            "passed_by_test": {},
            "top_symbols": [],
        })
        row["passed_symbols"] += 1
        row["passed_checks"] += count
        if count >= minimum:
            row["eligible_count"] += 1
        for label, n in symbol_tests.get(symbol, {}).items():
            row["passed_by_test"][label] = row["passed_by_test"].get(label, 0) + n
        row["top_symbols"].append({"symbol": symbol, "passed_checks": count, "eligible": count >= minimum})

    for row in sectors.values():
        row["passed_by_test"] = dict(sorted(row["passed_by_test"].items()))
        row["top_symbols"] = sorted(row["top_symbols"], key=lambda item: (-item["passed_checks"], item["symbol"]))[:5]

    return sorted(
        sectors.values(),
        key=lambda row: (-int(row.get("eligible_count", 0)), -int(row.get("passed_symbols", 0)), -int(row.get("passed_checks", 0)), str(row.get("sector"))),
    )

def parse_alert_key_for_summary(key: str) -> Tuple[str, Optional[str], str]:
    parts = str(key).split("|")
    symbol = parts[0] if parts else ""
    if len(parts) < 2:
        return symbol, None, "Other"
    kind = parts[1]
    if kind == "RSI":
        tf = parts[2] if len(parts) > 2 else None
        return symbol, tf, "RSI oversold"
    if kind == "RSI_PROGRESS":
        tf = parts[2] if len(parts) > 2 else None
        return symbol, tf, "RSI progression"
    if kind == "VOLUME":
        tf = parts[2] if len(parts) > 2 else None
        return symbol, tf, "Volume expansion"
    if kind == "MA_STRENGTH":
        tf = parts[2] if len(parts) > 2 else None
        return symbol, tf, "MA strength"
    if kind == "EMA":
        detail = parts[2] if len(parts) > 2 else ""
        if detail.startswith("9ema_touch"):
            detail_parts = detail.split("|")
            tf = parts[3] if len(parts) > 3 else (detail_parts[-1] if len(detail_parts) > 1 else None)
            return symbol, tf, "9EMA touch"
        # EMA compression state labels are usually <timeframe>:<assessment>.
        tf = detail.split(":", 1)[0] if detail else None
        return symbol, tf, "EMA compression"
    return symbol, None, kind


def build_run_summary(
    state: Dict[str, Any],
    alerts_state: Dict[str, Any],
    now: str,
    duration: float,
    selected_count: int,
    universe_count: int,
    selection_stats: Dict[str, Any],
    selected_tickers: Dict[str, str],
    delivered_messages: List[Dict[str, Any]],
    prefilter_messages: List[Dict[str, Any]],
    errors: List[str],
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    by_test: Dict[str, int] = {}
    by_timeframe: Dict[str, Dict[str, int]] = {}
    symbol_counts: Dict[str, int] = {}
    symbol_active_keys: Dict[str, set[str]] = {}
    passed_keys: List[str] = []
    for key, rec in alerts_state.items():
        if not isinstance(rec, dict):
            continue
        if rec.get("last_checked_utc") != now:
            continue
        if rec.get("last_skipped_utc") == now:
            continue
        if rec.get("error"):
            continue
        if not bool(rec.get("active", False)):
            continue
        symbol, tf, label = parse_alert_key_for_summary(key)
        symbol_active_keys.setdefault(symbol, set()).add(str(key))
        by_test[label] = by_test.get(label, 0) + 1
        if tf:
            tf_counts = by_timeframe.setdefault(label, {})
            tf_counts[tf] = tf_counts.get(tf, 0) + 1
        if alert_key_counts_toward_confluence(key, cfg):
            symbol_counts[symbol] = symbol_counts.get(symbol, 0) + 1
        passed_keys.append(key)
    minimum = max(1, int(cfg.get("min_passing_elements_per_opportunity", 1)))
    confluence_distribution: Dict[str, int] = {}
    for count in symbol_counts.values():
        bucket = f"{count}+" if count >= minimum else str(count)
        confluence_distribution[bucket] = confluence_distribution.get(bucket, 0) + 1
    eligible_symbols = sorted(
        [{"symbol": symbol, "passed_checks": count} for symbol, count in symbol_counts.items() if count >= minimum],
        key=lambda row: (-row["passed_checks"], row["symbol"]),
    )
    scoring_passed_total = sum(symbol_counts.values())
    shadow_passed_total = max(0, len(passed_keys) - scoring_passed_total)
    sector_outcomes = build_sector_outcomes(selected_tickers, alerts_state, now, cfg)
    active_sector_count = sum(1 for row in sector_outcomes if int(row.get("eligible_count", 0)) > 0 or int(row.get("passed_symbols", 0)) > 0)

    # Live output is a lead-discovery product, not a persistent-active-signal
    # leaderboard. A qualified monthly-RSI lead must show either a newly-fired
    # primary signal or a material *new* confirmation bundle in this run. This
    # preserves useful upgrades to an existing thesis without repeating the same
    # unchanged active names day after day.
    ranking_cfg = cfg.get("top_six_ranking", {}) if isinstance(cfg.get("top_six_ranking", {}), dict) else {}
    weights = ranking_cfg.get("signal_weights", {}) if isinstance(ranking_cfg.get("signal_weights", {}), dict) else {}
    monthly_rsi_weight = int(weights.get("monthly_rsi_progression", 100))
    hourly_touch_weight = int(weights.get("hourly_ema_touch", 20))
    volume_30m_weight = int(weights.get("volume_30m", 12))
    compression_30m_weight = int(weights.get("ema_compression_30m", 8))
    freshness_cfg = ranking_cfg.get("freshness", {}) if isinstance(ranking_cfg.get("freshness", {}), dict) else {}
    min_fresh_confirmations = max(1, int(freshness_cfg.get("min_new_confirmation_checks", 2)))
    min_fresh_technical_checks = max(1, int(freshness_cfg.get("min_new_technical_checks", min_fresh_confirmations)))
    enable_fresh_technical_leads = bool(freshness_cfg.get("enable_fresh_technical_leads", True))
    cooldown_hours = max(0, int(freshness_cfg.get("realert_cooldown_hours", 72)))
    delivery_state = state.setdefault("lead_delivery", {})
    # The monitor previously emitted persistent active-state rankings without a
    # delivery ledger. Seed the ledger from the last delivered ranking once so
    # yesterday's already-seen names do not reappear merely because this feature
    # is being enabled.
    if not delivery_state:
        prior_summary = state.get("last_run_summary", {}) if isinstance(state.get("last_run_summary", {}), dict) else {}
        prior_run_utc = prior_summary.get("run_utc")
        for prior_row in prior_summary.get("top_six", []) if isinstance(prior_summary.get("top_six", []), list) else []:
            if isinstance(prior_row, dict) and prior_row.get("symbol") and prior_run_utc:
                delivery_state[str(prior_row["symbol"])] = {
                    "last_delivered_utc": prior_run_utc,
                    "last_delivered_checks": int(prior_row.get("passed_checks", 0) or 0),
                    "freshness_label": "seeded prior delivery",
                }
    try:
        now_dt = datetime.strptime(now, "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        now_dt = None
    top_six = []
    for symbol, count in symbol_counts.items():
        if count < minimum:
            continue
        raw_name = selected_tickers.get(symbol, symbol)
        display_name, sector = display_name_and_sector(raw_name)
        # The Top 6 is an actionable equity shortlist, not a sector-neutral
        # leaderboard. Keep REIT / real-estate basket names out of it while
        # retaining them in the full Butterfly universe and alert detail.
        sector_key = sector.casefold()
        if "reit" in sector_key or "real estate" in sector_key:
            continue
        active_keys = symbol_active_keys.get(symbol, set())
        primary_key = f"{symbol}|RSI_PROGRESS|1m"
        has_monthly_rsi_progression = primary_key in active_keys
        primary_rec = alerts_state.get(primary_key, {})
        has_fresh_primary_lead = (
            has_monthly_rsi_progression
            and isinstance(primary_rec, dict)
            and primary_rec.get("triggered_at_utc") == now
        )
        fresh_confirmation_keys = sorted(
            key for key in active_keys
            if key != primary_key
            and alert_key_counts_toward_confluence(key, cfg)
            and isinstance(alerts_state.get(key), dict)
            and alerts_state[key].get("triggered_at_utc") == now
        )
        has_material_confirmation_upgrade = (
            has_monthly_rsi_progression
            and len(fresh_confirmation_keys) >= min_fresh_confirmations
        )
        # A separate path preserves high-quality, newly developing multi-timeframe
        # technical setups that lack the slower monthly-RSI primary. This prevents
        # the delivery feed from discarding real current-run discoveries such as
        # MRVL merely because their long-cycle RSI is not currently progressing.
        has_fresh_technical_lead = (
            enable_fresh_technical_leads
            and not has_monthly_rsi_progression
            and count >= minimum
            and len(fresh_confirmation_keys) >= min_fresh_technical_checks
        )
        if not (has_fresh_primary_lead or has_material_confirmation_upgrade or has_fresh_technical_lead):
            continue
        last_delivered = delivery_state.get(symbol, {}) if isinstance(delivery_state.get(symbol, {}), dict) else {}
        last_delivered_utc = last_delivered.get("last_delivered_utc")
        recent_delivery = False
        if last_delivered_utc and now_dt is not None and cooldown_hours:
            try:
                delivered_dt = datetime.strptime(str(last_delivered_utc), "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
                recent_delivery = (now_dt - delivered_dt).total_seconds() < cooldown_hours * 3600
            except ValueError:
                pass
        # A newly-fired monthly primary is always material. All confirmation-only
        # and technical discoveries respect the symbol-level cooldown.
        if recent_delivery and not has_fresh_primary_lead:
            continue
        has_hourly_ema_touch = f"{symbol}|EMA|9ema_touch|1h" in active_keys
        has_volume_30m = f"{symbol}|VOLUME|30m" in active_keys
        has_ema_compression_30m = any(
            key.startswith(f"{symbol}|EMA|30m_") for key in active_keys
        )
        leading_signals = []
        if has_fresh_primary_lead:
            leading_signals.append("New RSI↑ 1m")
        elif has_monthly_rsi_progression:
            leading_signals.append("RSI↑ 1m")
        elif has_fresh_technical_lead:
            leading_signals.append("Fresh technical")
        if has_hourly_ema_touch:
            leading_signals.append("9EMA 1h")
        if has_volume_30m:
            leading_signals.append("Vol 30m")
        if has_ema_compression_30m:
            leading_signals.append("EMA cmp 30m")
        leading_score = (
            monthly_rsi_weight * int(has_monthly_rsi_progression)
            + hourly_touch_weight * int(has_hourly_ema_touch)
            + volume_30m_weight * int(has_volume_30m)
            + compression_30m_weight * int(has_ema_compression_30m)
        )
        prior_checks = last_delivered.get("last_delivered_checks")
        first_seen_utc = last_delivered.get("first_seen_utc") or now
        active_evidence = []
        for active_key in sorted(active_keys):
            _symbol, timeframe, label = parse_alert_key_for_summary(active_key)
            active_evidence.append(f"{label}{' · ' + timeframe if timeframe else ''}")
        top_six.append({
            "symbol": symbol,
            "display_name": display_name,
            "sector": sector,
            "passed_checks": count,
            "previous_checks": int(prior_checks) if isinstance(prior_checks, int) else None,
            "first_seen_utc": first_seen_utc,
            "leading_score": leading_score,
            "leading_signals": leading_signals,
            "active_evidence": active_evidence,
            "fresh_primary_lead": has_fresh_primary_lead,
            "fresh_technical_lead": has_fresh_technical_lead,
            "fresh_confirmation_count": len(fresh_confirmation_keys),
            "freshness_label": (
                "new primary" if has_fresh_primary_lead
                else f"{len(fresh_confirmation_keys)} new confirmations" if has_material_confirmation_upgrade
                else f"fresh technical · {len(fresh_confirmation_keys)} new checks"
            ),
            "high_liquidity": is_high_liquidity_us_symbol(symbol, cfg),
        })
    top_six.sort(
        key=lambda row: (
            -int(row["leading_score"]),
            -int(row["passed_checks"]),
            -int(bool(row["high_liquidity"])),
            str(row["symbol"]),
        )
    )
    top_n = max(1, int(ranking_cfg.get("display_count", 12)))
    top_six = top_six[:top_n]
    for row in top_six:
        existing_delivery = delivery_state.get(row["symbol"], {}) if isinstance(delivery_state.get(row["symbol"], {}), dict) else {}
        delivery_state[row["symbol"]] = {
            "first_seen_utc": existing_delivery.get("first_seen_utc") or row.get("first_seen_utc") or now,
            "last_delivered_utc": now,
            "last_delivered_checks": int(row["passed_checks"]),
            "freshness_label": row["freshness_label"],
        }

    summary = {
        "run_utc": now,
        "duration_seconds": duration,
        "universe_symbols": universe_count,
        "scanned_symbols": selected_count,
        "selection": selection_stats,
        "passed_total_checks": scoring_passed_total,
        "shadow_passed_total_checks": shadow_passed_total,
        "passed_symbols": len(symbol_counts),
        "passed_by_test": dict(sorted(by_test.items())),
        "passed_by_timeframe": {k: dict(sorted(v.items())) for k, v in sorted(by_timeframe.items())},
        "confluence_distribution": dict(sorted(confluence_distribution.items())),
        "alert_minimum_checks": minimum,
        "alert_eligible_symbols": eligible_symbols[:20],
        "alert_eligible_symbol_count": len(eligible_symbols),
        "top_six": top_six,
        "top_display_count": top_n,
        "active_sector_count": active_sector_count,
        "sector_outcomes": sector_outcomes,
        "sector_report": cfg.get("sector_report", {}) if isinstance(cfg.get("sector_report", {}), dict) else {},
        "fresh_raw_passes": len(prefilter_messages),
        "fresh_delivered_alert_rows": len(delivered_messages),
        "fresh_delivered_symbols": len({str(row.get("symbol")) for row in delivered_messages if row.get("symbol")}),
        "errors_count": len(errors),
        "errors_sample": errors[:5],
    }
    state["last_run_summary"] = summary
    return summary



def format_top_six(summary: Dict[str, Any]) -> str:
    """Return a compact list of fresh, evidence-qualified leads only."""
    rows = summary.get("top_six") or []
    target_count = max(1, int(summary.get("top_display_count", 12)))
    if not rows:
        return ""
    lines = [f"🦋 New / upgraded leads — {len(rows)}"]
    for position, row in enumerate(rows, 1):
        liquidity = " · Top 50" if row.get("high_liquidity") else ""
        leading = f" · {' + '.join(row['leading_signals'])}" if row.get("leading_signals") else ""
        freshness = f" · {row.get('freshness_label')}" if row.get("freshness_label") else ""
        lines.append(
            f"{position}. ${row['symbol']} — {row['display_name']} "
            f"· {int(row['passed_checks'])} checks{freshness}{leading}{liquidity}"
        )
    return "\n".join(lines)


def compact_check_breakdown(passed_by_test: Dict[str, int]) -> str:
    label_map = {
        "RSI oversold": "RSI",
        "RSI progression": "RSI↑",
        "EMA compression": "EMA",
        "9EMA touch": "9EMA",
        "200EMA support": "200E",
        "200MA support": "200MA",
        "Volume expansion": "Vol",
        "MA strength": "MA↑",
    }
    return ", ".join(f"{label_map.get(label, label)} {count}" for label, count in passed_by_test.items())


def format_sector_outcome_report(summary: Dict[str, Any]) -> List[str]:
    """Compact per-sector outcome dashboard for the current run."""
    cfg = summary.get("sector_report") or {}
    if bool(cfg.get("enabled", True)) is False:
        return []
    outcomes = summary.get("sector_outcomes") or []
    if not outcomes:
        return []
    include_zero_opportunity = bool(cfg.get("include_zero_opportunity_sectors", False))
    include_pass_only = bool(cfg.get("include_pass_only_sectors", False))
    max_sectors = max(1, int(cfg.get("max_sectors", 50)))
    rows = []
    for row in outcomes:
        eligible = int(row.get("eligible_count", 0) or 0)
        passed_symbols = int(row.get("passed_symbols", 0) or 0)
        if eligible <= 0:
            if not include_zero_opportunity:
                continue
            if passed_symbols <= 0 or not include_pass_only:
                continue
        rows.append(row)
    rows = rows[:max_sectors]
    if not rows:
        return []
    eligible_sector_total = sum(1 for row in outcomes if int(row.get("eligible_count", 0) or 0) > 0)
    total_eligible = sum(int(row.get("eligible_count", 0) or 0) for row in outcomes)
    lines = [f"Sector opportunities: {total_eligible} eligible across {eligible_sector_total}/{len(outcomes)} sectors"]
    for row in rows:
        sector = row.get("sector", "Uncategorised")
        scanned = int(row.get("scanned_symbols", 0) or 0)
        passed_symbols = int(row.get("passed_symbols", 0) or 0)
        eligible = int(row.get("eligible_count", 0) or 0)
        checks = compact_check_breakdown(row.get("passed_by_test") or {})
        top = ", ".join(
            f"${item['symbol']}({item['passed_checks']})"
            for item in (row.get("top_symbols") or [])[:3]
        )
        status = f"{eligible} eligible / {passed_symbols} pass / {scanned} scanned"
        suffix_parts = []
        if checks:
            suffix_parts.append(checks)
        if top:
            suffix_parts.append("top " + top)
        suffix = " · " + " · ".join(suffix_parts) if suffix_parts else ""
        lines.append(f"• {sector}: {status}{suffix}")
    eligible_rows_total = sum(1 for row in outcomes if int(row.get("eligible_count", 0) or 0) > 0)
    omitted = max(0, eligible_rows_total - len(rows))
    if omitted > 0:
        lines.append(f"… {omitted} more opportunity sectors omitted")
    return lines

def format_run_summary(summary: Dict[str, Any]) -> str:
    """Lean Discord-friendly run summary.

    Keep this compact: routine no-op summaries should fit in one short line,
    while non-zero pass summaries add only one compact breakdown line.
    """
    selection = summary.get("selection") or {}
    bucket = ""
    if selection.get("shard_index") is not None and selection.get("shard_count"):
        bucket = f" · b{int(selection['shard_index']) + 1}/{selection['shard_count']}"
    near = selection.get("near_trigger_selected")
    near_text = f" · near {near}" if near not in {None, 0, "0"} else ""
    scanned = f"{summary['scanned_symbols']}/{summary['universe_symbols']}"
    passed = f"{summary['passed_total_checks']}/{summary['passed_symbols']}"
    minimum = summary.get("alert_minimum_checks", 1)
    eligible_count = int(summary.get("alert_eligible_symbol_count", 0) or 0)
    fresh_rows = int(summary.get("fresh_delivered_alert_rows", 0) or 0)
    fresh_symbols = int(summary.get("fresh_delivered_symbols", 0) or 0)
    fresh_text = f"fresh {fresh_symbols} names/{fresh_rows} rows" if fresh_rows else "fresh 0"
    lines = [
        f"🦋 Run: {scanned} scanned{bucket}{near_text} · pass {passed} · eligible {eligible_count} ({minimum}+) · {fresh_text}"
    ]

    passed_by_test = summary.get("passed_by_test") or {}
    if passed_by_test:
        checks = compact_check_breakdown(passed_by_test)
        lines.append(f"Checks: {checks}")
    eligible = summary.get("alert_eligible_symbols") or []
    if eligible and fresh_rows == 0:
        preview = ", ".join(f"${row['symbol']}({row['passed_checks']})" for row in eligible[:8])
        lines.append("Eligible: " + preview)
    # If fresh alert rows are printed below, do not prepend a long sector-state
    # dashboard. The sector dashboard describes all currently eligible state,
    # not just newly delivered names, which made short alerts look contradictory.
    if fresh_rows == 0:
        lines.extend(format_sector_outcome_report(summary))
    if summary.get("errors_count"):
        lines.append(f"Data errors: {summary['errors_count']}")
    return "\n".join(lines)

def format_sector_alerts(
    messages: List[Dict[str, Any]],
    max_total: int = 12,
    max_per_sector: int = 5,
    compact_threshold: int = 20,
    compact_max_per_sector: int = 3,
    max_high_liquidity_total: int = 20,
    show_high_liquidity_empty: bool = True,
) -> str:
    """Group alerts by sector and rank by highest-conviction opportunity.

    A single ticker can fire multiple checks in the same run. We merge those
    rows into one ticker block so the user sees the opportunity, not duplicate
    implementation events. Sector order favors the sector containing the
    highest-conviction opportunity first, then the strongest top-3 cluster.
    Tickers inside each sector sort by descending number of passed checks.
    """
    sectors: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for row in messages:
        sector = alert_sector_label(str(row.get("sector") or "Uncategorised"))
        symbol = str(row.get("symbol"))
        opp = sectors.setdefault(sector, {}).setdefault(symbol, {
            "sector": sector,
            "symbol": symbol,
            "display_name": row.get("display_name") or symbol,
            "signals": set(),
            "price": None,
            "rsi": None,
            "ema_spread": None,
            "ema_spread_pct": None,
            "volume_ratio": None,
            "passing_checks": 0,
            "rsi_lines": [],
            "ema_lines": [],
            "volume_lines": [],
            "strength_lines": [],
            "detail_lines": [],
            "relative_rsi_lines": [],
            "earnings_lines": [],
            "relative_rsi_pass_count": 0,
            "relative_rsi_fail_count": 0,
            "relative_rsi_spread_max": None,
        })
        opp["signals"].add(str(row.get("signal")))
        opp["passing_checks"] = int(opp.get("passing_checks", 0) or 0) + 1
        if row.get("price") is not None:
            price = float(row["price"])
            opp["price"] = price if opp["price"] is None else min(float(opp["price"]), price)
        if row.get("rsi") is not None:
            rsi = float(row["rsi"])
            opp["rsi"] = rsi if opp["rsi"] is None else min(float(opp["rsi"]), rsi)
        if row.get("ema_spread") is not None:
            spread = float(row["ema_spread"])
            opp["ema_spread"] = spread if opp["ema_spread"] is None else min(float(opp["ema_spread"]), spread)
        if row.get("ema_spread_pct") is not None:
            spread_pct = float(row["ema_spread_pct"])
            opp["ema_spread_pct"] = spread_pct if opp["ema_spread_pct"] is None else min(float(opp["ema_spread_pct"]), spread_pct)
        if row.get("volume_ratio") is not None:
            volume_ratio = float(row["volume_ratio"])
            opp["volume_ratio"] = volume_ratio if opp["volume_ratio"] is None else max(float(opp["volume_ratio"]), volume_ratio)
        if row.get("rsi_line"):
            opp["rsi_lines"].append(str(row["rsi_line"]))
        if row.get("ema_line"):
            opp["ema_lines"].append(str(row["ema_line"]))
        if row.get("volume_line"):
            opp["volume_lines"].append(str(row["volume_line"]))
        if row.get("strength_line"):
            opp["strength_lines"].append(str(row["strength_line"]))
        if row.get("relative_rsi_line"):
            line = str(row["relative_rsi_line"])
            if line not in opp["relative_rsi_lines"]:
                opp["relative_rsi_lines"].append(line)
        if row.get("earnings_line"):
            line = str(row["earnings_line"])
            if line not in opp["earnings_lines"]:
                opp["earnings_lines"].append(line)
        if row.get("relative_rsi_pass") is True:
            opp["relative_rsi_pass_count"] = int(opp.get("relative_rsi_pass_count", 0) or 0) + 1
        elif row.get("relative_rsi_pass") is False:
            opp["relative_rsi_fail_count"] = int(opp.get("relative_rsi_fail_count", 0) or 0) + 1
        spread = _clean_float(row.get("relative_rsi_spread"))
        if spread is not None:
            current = _clean_float(opp.get("relative_rsi_spread_max"))
            opp["relative_rsi_spread_max"] = spread if current is None else max(current, spread)
        if row.get("detail_line"):
            detail = str(row["detail_line"])
            if detail not in opp["detail_lines"]:
                opp["detail_lines"].append(detail)

    def sector_key(item: Tuple[str, Dict[str, Dict[str, Any]]]) -> Tuple[Any, ...]:
        sector, opportunities = item
        rows = list(opportunities.values())
        pass_counts = sorted((int(r.get("passing_checks", 0) or 0) for r in rows), reverse=True)
        top_pass = pass_counts[0] if pass_counts else 0
        top3_sum = sum(pass_counts[:3])
        triple_count = sum(1 for r in rows if len({"RSI", "EMA", "VOLUME", "STRENGTH"}.intersection(r["signals"])) >= 3)
        dual_count = sum(1 for r in rows if len({"RSI", "EMA", "VOLUME", "STRENGTH"}.intersection(r["signals"])) >= 2)
        volume_ratios = [float(r["volume_ratio"]) for r in rows if r.get("volume_ratio") is not None]
        avg_volume_ratio = sum(volume_ratios) / len(volume_ratios) if volume_ratios else 0.0
        # Preferred ordering: the sector with the single highest-conviction
        # opportunity comes first; use top-3 strength and eligible count only as
        # tie-breakers.
        return (-top_pass, -top3_sum, -triple_count, -dual_count, -len(rows), -avg_volume_ratio, sector)

    def row_key(row: Dict[str, Any]) -> Tuple[Any, ...]:
        rsi = float(row.get("rsi")) if row.get("rsi") is not None else 999.0
        ema_spread_pct = float(row.get("ema_spread_pct")) if row.get("ema_spread_pct") is not None else 999999.0
        ema_spread = float(row.get("ema_spread")) if row.get("ema_spread") is not None else 999999.0
        volume_ratio = float(row.get("volume_ratio")) if row.get("volume_ratio") is not None else 0.0
        high_liquidity_volume_boost = 1 if (is_high_liquidity_us_symbol(str(row.get("symbol"))) and "VOLUME" in row["signals"]) else 0
        relative_rsi_boost = int(row.get("relative_rsi_pass_count", 0) or 0)
        relative_rsi_spread = float(row.get("relative_rsi_spread_max")) if row.get("relative_rsi_spread_max") is not None else -999.0
        signal_count_rank = -len({"RSI", "EMA", "VOLUME", "STRENGTH"}.intersection(row["signals"]))
        passing_checks_rank = -int(row.get("passing_checks", 0) or 0)
        return (passing_checks_rank, -relative_rsi_boost, -high_liquidity_volume_boost, signal_count_rank, -volume_ratio, -relative_rsi_spread, rsi, ema_spread_pct, ema_spread, str(row.get("symbol")))

    def lean_alert_text(text: str) -> str:
        """Compact alert wording for chat: short timeframes, no filler words."""
        replacements = {
            "30-minute": "30m",
            "1-hour": "1h",
            "4-hour": "4h",
            "daily": "1d",
            "weekly": "1w",
            "monthly": "1m",
            " continuous ": " ",
            " close ": " ",
            " · close ": " · ",
            " price touched ": " touched ",
            " RSI progressing upward from ": " RSI ↑ from ",
            " volume ": " vol ",
            " average": " avg",
        }
        compact = str(text)
        for old, new in replacements.items():
            compact = compact.replace(old, new)
        while "  " in compact:
            compact = compact.replace("  ", " ")
        return compact.strip()

    def dry_check_text(label: str, text: str) -> str:
        """Remove words already carried by the family header."""
        compact = lean_alert_text(text)
        if label == "RSI":
            compact = compact.replace("✅ RSI ", "✅ ")
            compact = compact.replace(" RSI ↑", " ↑")
            compact = compact.replace(" RSI(", " (")
        elif label == "Volume":
            compact = compact.replace("✅ vol ", "✅ ")
            compact = compact.replace(" vol ", " ")
        elif label == "Strength":
            compact = compact.replace("✅ Strength ", "✅ ")
        while "  " in compact:
            compact = compact.replace("  ", " ")
        return compact.strip()

    def render_check_block(label: str, entries: List[str], prefix: str = "") -> str:
        """Render alert checks with each check-marked item on its own line."""
        cleaned: List[str] = []
        for entry in entries:
            text = str(entry)
            if prefix:
                text = text.removeprefix(prefix)
            for part in text.split(" | "):
                part = dry_check_text(label, part.strip())
                if part:
                    cleaned.append(part)
        if not cleaned:
            return ""
        if any(part.startswith("✅") for part in cleaned):
            return label + ":\n" + "\n".join(cleaned)
        return label + ": " + " | ".join(cleaned)

    def render_opportunity(row: Dict[str, Any]) -> str:
        lines = [f"${row['symbol']} — {row['display_name']}"]
        if row["rsi_lines"]:
            lines.append(render_check_block("RSI", row["rsi_lines"], "RSI: "))
        if row["ema_lines"]:
            lines.append(render_check_block("EMAs", row["ema_lines"], "EMAs: "))
        if row["volume_lines"]:
            lines.append(render_check_block("Volume", row["volume_lines"], "Volume: "))
        if row.get("strength_lines"):
            lines.append(render_check_block("Strength", row["strength_lines"], "Strength: "))
        if row.get("relative_rsi_lines"):
            lines.append(render_check_block("Relative RSI", row["relative_rsi_lines"]))
        if row.get("earnings_lines"):
            lines.append("Earnings:\n" + "\n".join(row["earnings_lines"]))
        # Keep detailed price/bar diagnostics in state, not routine alerts.
        return "\n".join(line for line in lines if line).rstrip()

    all_ranked: List[Tuple[str, Dict[str, Any]]] = []
    for sector, opportunities in sorted(sectors.items(), key=sector_key):
        for row in sorted(opportunities.values(), key=row_key):
            all_ranked.append((sector, row))

    high_liquidity_ranked = [
        (sector, row)
        for sector, row in all_ranked
        if is_high_liquidity_us_symbol(str(row.get("symbol")))
    ]
    regular_ranked = [
        (sector, row)
        for sector, row in all_ranked
        if not is_high_liquidity_us_symbol(str(row.get("symbol")))
    ]

    effective_max_total = max(1, int(max_total))
    max_per_sector = max(1, int(max_per_sector))
    compact_threshold = max(1, int(compact_threshold))
    compact_max_per_sector = max(1, int(compact_max_per_sector))
    max_high_liquidity_total = max(1, int(max_high_liquidity_total))
    if len(all_ranked) > compact_threshold:
        max_per_sector = min(max_per_sector, compact_max_per_sector)
        # In busy runs, cap each sector but continue through sectors so the user
        # sees where opportunities cluster instead of only one dominant bucket.
        effective_max_total = max(effective_max_total, len(sectors) * max_per_sector)

    sections: List[str] = []
    top50_selected = [row for _, row in high_liquidity_ranked[:max_high_liquidity_total]]
    if top50_selected:
        volume_count = sum(1 for r in top50_selected if "VOLUME" in r["signals"])
        strength_count = sum(1 for r in top50_selected if "STRENGTH" in r["signals"])
        multi_count = sum(1 for r in top50_selected if len({"RSI", "EMA", "VOLUME", "STRENGTH"}.intersection(r["signals"])) >= 2)
        relative_strong_count = sum(1 for r in top50_selected if int(r.get("relative_rsi_pass_count", 0) > 0))
        header_parts = []
        if relative_strong_count:
            header_parts.append(f"{relative_strong_count} RSI>SPY")
        if volume_count:
            header_parts.append(f"{volume_count} Volume")
        if strength_count:
            header_parts.append(f"{strength_count} MA↑")
        if multi_count:
            header_parts.append(f"{multi_count} multi")
        header = f"## Top 50 Most Liquid — showing {len(top50_selected)}/{len(high_liquidity_ranked)}"
        if header_parts:
            header += " (" + ", ".join(header_parts) + ")"
        body = "\n\n".join(render_opportunity(r) for r in top50_selected)
        omitted_top50 = len(high_liquidity_ranked) - len(top50_selected)
        if omitted_top50 > 0:
            body += f"\n\n… {omitted_top50} more Top 50 liquid names"
        sections.append(f"{header}\n\n{body}")
    elif show_high_liquidity_empty:
        sections.append("## Top 50 Most Liquid — none in this alert")

    max_total = effective_max_total
    selected_by_sector: Dict[str, List[Dict[str, Any]]] = {}
    selected_total = 0
    for sector, row in regular_ranked:
        if selected_total >= max_total:
            break
        bucket = selected_by_sector.setdefault(sector, [])
        if len(bucket) >= max_per_sector:
            continue
        bucket.append(row)
        selected_total += 1

    regular_sector_totals: Dict[str, int] = {}
    for sector, _row in regular_ranked:
        regular_sector_totals[sector] = regular_sector_totals.get(sector, 0) + 1

    if selected_by_sector:
        sections.append("## Butterfly Non-Top 50")

    for idx, (sector, rows) in enumerate(selected_by_sector.items(), 1):
        total_rows = regular_sector_totals.get(sector, len(rows))
        rsi_count = sum(1 for r in rows if "RSI" in r["signals"])
        ema_count = sum(1 for r in rows if "EMA" in r["signals"])
        volume_count = sum(1 for r in rows if "VOLUME" in r["signals"])
        strength_count = sum(1 for r in rows if "STRENGTH" in r["signals"])
        triple_count = sum(1 for r in rows if len({"RSI", "EMA", "VOLUME", "STRENGTH"}.intersection(r["signals"])) >= 3)
        dual_count = sum(1 for r in rows if len({"RSI", "EMA", "VOLUME", "STRENGTH"}.intersection(r["signals"])) >= 2)
        noun = "opportunity" if len(rows) == 1 else "opportunities"
        header_parts = []
        if rsi_count:
            header_parts.append(f"{rsi_count} RSI")
        if ema_count:
            header_parts.append(f"{ema_count} EMA")
        if volume_count:
            header_parts.append(f"{volume_count} Volume")
        if strength_count:
            header_parts.append(f"{strength_count} MA↑")
        if triple_count:
            header_parts.append(f"{triple_count} triple")
        if dual_count:
            header_parts.append(f"{dual_count} multi")
        header = f"## {idx}. {sector} — showing {len(rows)}/{total_rows} {noun}"
        if total_rows > 5:
            header += " 🌊 Sector Tide"
        if header_parts:
            header += " (" + ", ".join(header_parts) + ")"
        body = "\n\n".join(render_opportunity(r) for r in rows)
        omitted_in_sector = total_rows - len(rows)
        if omitted_in_sector > 0:
            body += f"\n\n… {omitted_in_sector} more in {sector}"
        sections.append(f"{header}\n\n{body}")

    omitted = len(regular_ranked) - selected_total
    if omitted > 0:
        sections.append(f"… {omitted} more eligible non-Top-50 opportunities suppressed by alert cap")
    return "\n\n".join(sections)


def _json_safe(value: Any) -> Any:
    if isinstance(value, set):
        return sorted(str(v) for v in value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _clean_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        number = float(value)
        if math.isfinite(number):
            return number
    except Exception:
        return None
    return None


def _category_memberships(symbol: str, cfg: Dict[str, Any]) -> List[str]:
    categories: List[str] = []
    raw_categories = cfg.get("categories", {}) if isinstance(cfg.get("categories", {}), dict) else {}
    for category, members in raw_categories.items():
        if isinstance(members, dict) and symbol in members:
            categories.append(str(category))
        elif isinstance(members, list) and symbol in members:
            categories.append(str(category))
    if symbol in (cfg.get("tickers", {}) if isinstance(cfg.get("tickers", {}), dict) else {}):
        categories.append("Core Watchlist")
    return sorted(set(categories))


def build_audit_opportunities(messages: List[Dict[str, Any]], cfg: Dict[str, Any], now: str) -> List[Dict[str, Any]]:
    """Build ranked opportunity records for append-only outcome research.

    This mirrors alert presentation rules but records every eligible opportunity,
    including those collapsed by display caps. Records are intentionally
    symbol-level rather than implementation-event-level so later outcome analysis
    can ask which confluence mix worked.
    """
    if not messages:
        return []
    alert_cfg = cfg.get("alert_output", {}) if isinstance(cfg.get("alert_output", {}), dict) else {}
    max_total = max(1, int(alert_cfg.get("max_opportunities", 12)))
    max_per_sector = max(1, int(alert_cfg.get("max_opportunities_per_sector", 5)))
    compact_threshold = max(1, int(alert_cfg.get("compact_when_total_opportunities_above", 20)))
    compact_max_per_sector = max(1, int(alert_cfg.get("compact_max_opportunities_per_sector", alert_cfg.get("compact_max_opportunities", 3))))
    max_high_liquidity_total = max(1, int(alert_cfg.get("max_high_liquidity_opportunities", 20)))

    sectors: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for row in messages:
        sector = alert_sector_label(str(row.get("sector") or "Uncategorised"))
        symbol = str(row.get("symbol"))
        opp = sectors.setdefault(sector, {}).setdefault(symbol, {
            "run_utc": now,
            "symbol": symbol,
            "display_name": row.get("display_name") or symbol,
            "sector": sector,
            "signals": set(),
            "check_labels": [],
            "timeframes": set(),
            "entry_price": None,
            "entry_bar_utc": None,
            "rsi_min": None,
            "ema_spread_min": None,
            "ema_spread_pct_min": None,
            "volume_ratio_max": None,
            "detail_lines": [],
            "raw_lines": [],
            "scoring_lines": [],
            "shadow_check_labels": [],
            "relative_rsi_observations": [],
        })
        signal = str(row.get("signal") or "UNKNOWN")
        opp["signals"].add(signal)
        comparisons = row.get("relative_rsi_comparisons")
        if isinstance(comparisons, dict):
            opp["relative_rsi_observations"].append({
                "timeframe": str(row.get("timeframe") or ""),
                "comparisons": comparisons,
            })
        # Preserve line families for later pattern analysis.
        for key, label in (("rsi_line", "RSI progression"), ("ema_line", "EMA"), ("volume_line", "Volume"), ("strength_line", "MA strength")):
            if row.get(key):
                line = str(row[key])
                opp["raw_lines"].append(line)
                is_scoring_line = row_counts_toward_confluence(row, cfg)
                if is_scoring_line:
                    opp["scoring_lines"].append(line)
                timeframe_label_map = {
                    "30-minute": "30m",
                    "1-hour": "1h",
                    "4-hour": "4h",
                    "daily": "1d",
                    "weekly": "1w",
                    "monthly": "1m",
                }
                for label_text, tf_value in timeframe_label_map.items():
                    if label_text in line:
                        opp["timeframes"].add(tf_value)
                if label == "EMA":
                    if "spread" in line or "flat-rising" in line:
                        check_label = "EMA compression"
                    elif "9EMA" in line:
                        check_label = "9EMA touch"
                    else:
                        check_label = "EMA"
                else:
                    check_label = label
                if is_scoring_line:
                    opp["check_labels"].append(check_label)
                else:
                    opp["shadow_check_labels"].append(check_label)
        if row.get("detail_line"):
            detail = str(row["detail_line"])
            opp["detail_lines"].append(detail)
            # Detail lines usually contain `Bar: YYYY-MM-DD HH:MM UTC`.
            if "Bar:" in detail and not opp.get("entry_bar_utc"):
                opp["entry_bar_utc"] = detail.split("Bar:", 1)[1].strip()
        price = _clean_float(row.get("price"))
        if price is not None:
            current = _clean_float(opp.get("entry_price"))
            opp["entry_price"] = price if current is None else min(current, price)
        rsi = _clean_float(row.get("rsi"))
        if rsi is not None:
            current = _clean_float(opp.get("rsi_min"))
            opp["rsi_min"] = rsi if current is None else min(current, rsi)
        spread = _clean_float(row.get("ema_spread"))
        if spread is not None:
            current = _clean_float(opp.get("ema_spread_min"))
            opp["ema_spread_min"] = spread if current is None else min(current, spread)
        spread_pct = _clean_float(row.get("ema_spread_pct"))
        if spread_pct is not None:
            current = _clean_float(opp.get("ema_spread_pct_min"))
            opp["ema_spread_pct_min"] = spread_pct if current is None else min(current, spread_pct)
        vol_ratio = _clean_float(row.get("volume_ratio"))
        if vol_ratio is not None:
            current = _clean_float(opp.get("volume_ratio_max"))
            opp["volume_ratio_max"] = vol_ratio if current is None else max(current, vol_ratio)

    def sector_key(item: Tuple[str, Dict[str, Dict[str, Any]]]) -> Tuple[Any, ...]:
        sector, opportunities = item
        rows = list(opportunities.values())
        pass_counts = sorted((len(r.get("scoring_lines") or []) for r in rows), reverse=True)
        top_pass = pass_counts[0] if pass_counts else 0
        top3_sum = sum(pass_counts[:3])
        avg_volume_ratio = sum((_clean_float(r.get("volume_ratio_max")) or 0.0) for r in rows) / max(1, len(rows))
        return (-top_pass, -top3_sum, -len(rows), -avg_volume_ratio, sector)

    def row_key(row: Dict[str, Any]) -> Tuple[Any, ...]:
        high_liquidity_volume_boost = 1 if (
            is_high_liquidity_us_symbol(str(row.get("symbol")), cfg)
            and _clean_float(row.get("volume_ratio_max")) is not None
        ) else 0
        return (
            -len(row.get("scoring_lines") or []),
            -high_liquidity_volume_boost,
            -len(row.get("signals") or []),
            -(_clean_float(row.get("volume_ratio_max")) or 0.0),
            _clean_float(row.get("rsi_min")) if _clean_float(row.get("rsi_min")) is not None else 999.0,
            _clean_float(row.get("ema_spread_pct_min")) if _clean_float(row.get("ema_spread_pct_min")) is not None else 999999.0,
            str(row.get("symbol")),
        )

    all_ranked: List[Dict[str, Any]] = []
    sector_rank = 0
    for sector, opportunities in sorted(sectors.items(), key=sector_key):
        sector_rank += 1
        rows = sorted(opportunities.values(), key=row_key)
        for sector_opportunity_rank, row in enumerate(rows, 1):
            row["sector_rank"] = sector_rank
            row["sector_opportunity_rank"] = sector_opportunity_rank
            all_ranked.append(row)

    if len(all_ranked) > compact_threshold:
        max_per_sector = min(max_per_sector, compact_max_per_sector)
        max_total = max(max_total, len(sectors) * max_per_sector)

    high_liquidity_symbols = {
        str(row.get("symbol"))
        for row in all_ranked
        if is_high_liquidity_us_symbol(str(row.get("symbol")), cfg)
    }
    high_liquidity_displayed: set[str] = set()
    for row in all_ranked:
        symbol = str(row.get("symbol"))
        if symbol in high_liquidity_symbols:
            high_liquidity_displayed.add(symbol)
            if len(high_liquidity_displayed) >= max_high_liquidity_total:
                break

    selected_counts: Dict[str, int] = {}
    selected_total = 0
    for global_rank, row in enumerate(all_ranked, 1):
        sector = str(row.get("sector"))
        symbol = str(row.get("symbol"))
        is_top50 = symbol in high_liquidity_symbols
        in_sector_selected = selected_counts.get(sector, 0)
        regular_displayed = (not is_top50) and selected_total < max_total and in_sector_selected < max_per_sector
        displayed = symbol in high_liquidity_displayed or regular_displayed
        if regular_displayed:
            selected_counts[sector] = in_sector_selected + 1
            selected_total += 1
        row["global_rank"] = global_rank
        row["displayed_in_alert"] = displayed
        row["collapsed_by_alert_cap"] = not displayed
        row["passed_checks"] = len(row.get("scoring_lines") or [])
        row["shadow_checks"] = len(row.get("raw_lines") or []) - len(row.get("scoring_lines") or [])
        row["signals"] = sorted(str(v) for v in row.get("signals", set()))
        row["check_labels"] = sorted(set(str(v) for v in row.get("check_labels", [])))
        row["shadow_check_labels"] = sorted(set(str(v) for v in row.get("shadow_check_labels", [])))
        row["timeframes"] = sorted(str(v) for v in row.get("timeframes", set()))
        row["categories"] = _category_memberships(str(row.get("symbol")), cfg)
        row["audit_id"] = hashlib.sha256(
            f"{now}|{row.get('symbol')}|{row.get('sector')}|{row.get('passed_checks')}|{','.join(row['check_labels'])}".encode()
        ).hexdigest()[:20]
    return all_ranked


def append_opportunity_audit_log(
    state: Dict[str, Any],
    messages: List[Dict[str, Any]],
    cfg: Dict[str, Any],
    now: str,
    dry_run: bool,
) -> Dict[str, Any]:
    audit_cfg = cfg.get("audit_log", {}) if isinstance(cfg.get("audit_log", {}), dict) else {}
    if dry_run or not bool(audit_cfg.get("enabled", True)) or not messages:
        return {"enabled": bool(audit_cfg.get("enabled", True)), "written": 0, "skipped": 0}
    base = Path(str(audit_cfg.get("directory") or BUTTERFLY_BASE))
    jsonl_path = Path(os.environ.get("BUTTERFLY_AUDIT_PATH") or str(audit_cfg.get("jsonl_path") or base / "audit.jsonl")).expanduser()
    csv_env = os.environ.get("BUTTERFLY_AUDIT_CSV_PATH")
    csv_path = Path(csv_env).expanduser() if csv_env else None
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    if csv_path:
        csv_path.parent.mkdir(parents=True, exist_ok=True)

    opportunities = build_audit_opportunities(messages, cfg, now)
    seen = state.setdefault("opportunity_audit_seen_ids", [])
    seen_set = set(str(x) for x in seen if x)
    to_write = [opp for opp in opportunities if str(opp.get("audit_id")) not in seen_set]
    if not to_write:
        state["last_opportunity_audit"] = {"run_utc": now, "written": 0, "eligible": len(opportunities), "jsonl_path": jsonl_path.name, "csv_path": csv_path.name if csv_path else None}
        return {"enabled": True, "eligible": len(opportunities), "written": 0, "skipped": len(opportunities), "jsonl_path": jsonl_path.name, "csv_path": csv_path.name if csv_path else None}

    json_fields_to_drop = set()
    with jsonl_path.open("a", encoding="utf-8") as f:
        for opp in to_write:
            clean = {k: _json_safe(v) for k, v in opp.items() if k not in json_fields_to_drop}
            f.write(json.dumps(clean, sort_keys=True) + "\n")

    csv_fields = [
        "audit_id", "run_utc", "symbol", "display_name", "sector", "categories",
        "global_rank", "sector_rank", "sector_opportunity_rank", "displayed_in_alert", "collapsed_by_alert_cap",
        "passed_checks", "shadow_checks", "signals", "check_labels", "shadow_check_labels", "entry_price", "entry_bar_utc",
        "rsi_min", "ema_spread_min", "ema_spread_pct_min", "volume_ratio_max",
    ]
    if csv_path is not None:
      write_header = not csv_path.exists() or csv_path.stat().st_size == 0
      with csv_path.open("a", newline="", encoding="utf-8") as f:
          writer = csv.DictWriter(f, fieldnames=csv_fields)
          if write_header:
              writer.writeheader()
          for opp in to_write:
              writer.writerow({
                  field: json.dumps(opp.get(field), sort_keys=True) if isinstance(opp.get(field), (list, dict, set)) else opp.get(field)
                  for field in csv_fields
              })

    seen.extend(str(opp.get("audit_id")) for opp in to_write)
    max_seen = int(audit_cfg.get("max_seen_ids", 20000))
    if len(seen) > max_seen:
        del seen[:-max_seen]
    result = {
        "run_utc": now,
        "eligible": len(opportunities),
        "written": len(to_write),
        "skipped": len(opportunities) - len(to_write),
        "jsonl_path": str(jsonl_path),
        "csv_path": str(csv_path),
    }
    state["last_opportunity_audit"] = result
    return result


def update_ema_snapshot(
    state: Dict[str, Any], symbol: str, now: str, bar_time: int, close: float, ema9: float, ema200: float
) -> None:
    snapshots = state.setdefault("ema_snapshots", {}).setdefault(symbol, [])
    bar_utc = fmt_time(bar_time)
    item = {
        "bar_utc": bar_utc,
        "checked_utc": now,
        "close": round(close, 4),
        "ema_9": round(ema9, 4),
        "ema_200": round(ema200, 4),
        "spread": round(abs(ema9 - ema200), 4),
        "spread_pct": round((abs(ema9 - ema200) / close * 100.0), 4) if close else None,
    }
    if snapshots and snapshots[-1].get("bar_utc") == bar_utc:
        snapshots[-1] = item
    else:
        snapshots.append(item)
    del snapshots[:-12]


def monthly_ema_touch_is_due(market: str, now_utc: datetime, touch_cfg: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None, timeframe: str = "1m") -> bool:
    """Fast EMA-touch frames run in market windows; higher frames run at the daily check window."""
    if os.environ.get("BUTTERFLY_FORCE_MONTHLY_EMA_TOUCH", "").lower() in {"1", "true", "yes"}:
        return True
    cfg = cfg or {}
    if signal_runs_every_timeframe(touch_cfg, cfg):
        return market_is_in_check_window(market, now_utc, cfg)
    if timeframe in {"30m", "1h", "4h"}:
        return market_is_in_check_window(market, now_utc, cfg)
    return daily_rsi_is_due(market, now_utc, touch_cfg, cfg)


def ema_touch_timeframe_specs(touch_cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    raw = touch_cfg.get("timeframes", ["30m", "1h", "4h", "1d", "1w", "1m"])
    if not isinstance(raw, list):
        raw = [raw]
    defaults: Dict[str, Dict[str, Any]] = {
        "30m": {"id": "30m", "interval": "30m", "range": "60d", "label": "30-minute", "min_bars": 30},
        "1h": {"id": "1h", "interval": "1h", "range": "60d", "label": "1-hour", "min_bars": 30},
        "4h": {"id": "4h", "interval": "4h", "range": "1y", "label": "4-hour", "min_bars": 30},
        "1d": {"id": "1d", "interval": "1d", "range": "1y", "label": "daily", "min_bars": 30},
        "1w": {"id": "1w", "interval": "1wk", "range": "5y", "label": "weekly", "min_bars": 30},
        "1m": {"id": "1m", "interval": "1mo", "range": "10y", "label": "monthly", "min_bars": 10},
    }
    result: Dict[str, Dict[str, Any]] = {}
    for item in raw:
        if isinstance(item, dict):
            tf_id = str(item.get("id") or item.get("timeframe") or item.get("interval") or "1m")
            base = dict(defaults.get(tf_id, {"id": tf_id, "interval": tf_id, "range": "1y", "label": tf_id, "min_bars": 30}))
            base.update(item)
            base["id"] = tf_id
        else:
            tf_id = str(item)
            base = dict(defaults.get(tf_id, {"id": tf_id, "interval": tf_id, "range": "1y", "label": tf_id, "min_bars": 30}))
        result[tf_id] = base
    return result


def evaluate_monthly_ema_touch_signal(
    symbol: str,
    name: str,
    timestamps: List[int],
    closes: List[float],
    highs: List[float],
    lows: List[float],
    touch_cfg: Dict[str, Any],
    rec: Dict[str, Any],
    timeframe_id: str = "1m",
    timeframe_label: str = "monthly",
) -> Optional[Dict[str, Any]]:
    period = max(2, int(touch_cfg.get("period", 9)))
    tolerance_pct = float(touch_cfg.get("touch_tolerance_pct", 0.5))
    reset_distance_pct = float(touch_cfg.get("reset_distance_pct", max(2.0, tolerance_pct * 3.0)))
    if len(closes) < period or len(highs) < period or len(lows) < period:
        raise RuntimeError(f"not enough monthly bars for EMA({period}) touch")

    ema_values = ema_series(closes, period)
    if ema_values[-1] is None:
        raise RuntimeError(f"latest EMA({period}) value missing")

    close = float(closes[-1])
    high = float(highs[-1])
    low = float(lows[-1])
    ema_value = float(ema_values[-1])
    bar_dt = datetime.fromtimestamp(timestamps[-1], tz=timezone.utc)
    bar_utc = fmt_time(timestamps[-1])
    # Yahoo's in-progress monthly candle timestamp can move intraday. Use a stable
    # YYYY-MM key for monthly debounce, otherwise use the concrete bar timestamp.
    trigger_bar_key = bar_dt.strftime("%Y-%m") if timeframe_id == "1m" else bar_utc
    legacy_trigger_bar = rec.get("last_trigger_bar_utc")
    legacy_trigger_month_key = None
    if timeframe_id == "1m" and isinstance(legacy_trigger_bar, str) and len(legacy_trigger_bar) >= 7:
        legacy_trigger_month_key = legacy_trigger_bar[:7]
    tolerance = abs(ema_value) * tolerance_pct / 100.0
    touched = (low - tolerance) <= ema_value <= (high + tolerance)
    close_distance_pct = (abs(close - ema_value) / ema_value * 100.0) if ema_value else float("inf")
    near_touch = close_distance_pct <= tolerance_pct
    max_touch_distance_pct = float(touch_cfg.get("max_touch_distance_pct", reset_distance_pct))
    touch_still_near = touched and close_distance_pct <= max_touch_distance_pct
    trigger = near_touch or touch_still_near

    rec.update({
        "last_price": round(close, 4),
        "last_bar_utc": bar_utc,
        "last_ema_9_monthly": round(ema_value, 4),
        "last_monthly_high": round(high, 4),
        "last_monthly_low": round(low, 4),
        "last_touch_distance_pct": round(close_distance_pct, 3),
        "last_conditions": {
            "monthly_low_high_touched_ema9": touched,
            "monthly_touch_still_near_ema9": touch_still_near,
            "monthly_close_near_ema9": near_touch,
        },
        "error": None,
    })

    if trigger:
        if rec.get("last_trigger_bar_key") != trigger_bar_key and legacy_trigger_month_key != trigger_bar_key:
            rec["active"] = True
            rec["last_trigger_bar_utc"] = bar_utc
            rec["last_trigger_bar_key"] = trigger_bar_key
            display_name, sector = display_name_and_sector(name)
            close_side = "+" if close >= ema_value else "-"
            return {
                "sector": sector,
                "symbol": symbol,
                "display_name": display_name,
                "signal": "EMA",
                "timeframe": timeframe_id,
                "price": close,
                "rsi": None,
                "ema_spread": None,
                "ema_spread_pct": close_distance_pct,
                "volume_ratio": None,
                "rsi_line": None,
                "ema_line": f"EMAs: ✅ {timeframe_label} 9EMA ${ema_value:.2f} · close {close_side}{close_distance_pct:.2f}%",
                "volume_line": None,
                "detail_line": None,
            }
    elif close_distance_pct >= reset_distance_pct:
        rec["active"] = False
    return None


def ema_timeframe_specs(ema_cfg: Dict[str, Any]) -> List[Dict[str, str]]:
    """Return configured intraday EMA timeframes while preserving legacy 1h defaults."""
    raw_timeframes = ema_cfg.get("timeframes")
    if raw_timeframes is None:
        raw_timeframes = [{
            "id": "1h",
            "interval": str(ema_cfg.get("interval", "1h")),
            "range": str(ema_cfg.get("range", "60d")),
            "label": "1-hour",
        }]
    if not isinstance(raw_timeframes, list):
        raw_timeframes = [raw_timeframes]

    specs: List[Dict[str, str]] = []
    for item in raw_timeframes:
        if isinstance(item, dict):
            tf_id = str(item.get("id") or item.get("timeframe") or item.get("interval") or "1h")
            interval = str(item.get("interval") or tf_id)
            range_ = str(item.get("range") or ema_cfg.get("range", "60d"))
            label = str(item.get("label") or tf_id)
        else:
            tf_id = str(item)
            interval = tf_id
            range_ = str(ema_cfg.get("range", "60d"))
            label = "1-hour" if tf_id == "1h" else tf_id
        specs.append({"id": tf_id, "interval": interval, "range": range_, "label": label})
    return specs


def ema_state_label(timeframe_id: str, assessment_label: str) -> str:
    """Keep legacy 1h EMA debounce keys stable; namespace additional timeframes."""
    return assessment_label if timeframe_id == "1h" else f"{timeframe_id}_{assessment_label}"


def ema_display_label(timeframe_label: str, assessment_label: str) -> str:
    return assessment_label if timeframe_label == "1-hour" else f"{timeframe_label} {assessment_label}"


def evaluate_ema_signal(
    symbol: str,
    name: str,
    timestamps: List[int],
    closes: List[float],
    ema_cfg: Dict[str, Any],
    label: str,
    rec: Dict[str, Any],
    timeframe_id: str = "1h",
) -> Optional[Dict[str, Any]]:
    ema9_values = ema_series(closes, 9)
    ema200_values = ema_series(closes, 200)
    if ema9_values[-1] is None or ema200_values[-1] is None:
        raise RuntimeError("latest EMA value missing")
    if ema9_values[-2] is None or ema200_values[-2] is None:
        raise RuntimeError("prior EMA value missing")

    close = closes[-1]
    ema9 = float(ema9_values[-1])
    ema200 = float(ema200_values[-1])
    prev_ema9 = float(ema9_values[-2])
    prev_ema200 = float(ema200_values[-2])
    spread = abs(ema9 - ema200)
    spread_pct = (spread / close * 100.0) if close > 0 else float("inf")
    prev_spread = abs(float(ema9_values[-2]) - float(ema200_values[-2]))
    prev2_spread = abs(float(ema9_values[-3]) - float(ema200_values[-3])) if ema9_values[-3] is not None and ema200_values[-3] is not None else prev_spread

    spread_mode = str(ema_cfg.get("spread_mode", "absolute")).lower()
    max_spread = float(ema_cfg.get("max_spread", 1.0))
    reset_spread = float(ema_cfg.get("reset_spread", max_spread * 1.5))
    max_spread_pct = float(ema_cfg.get("max_spread_pct", 2.82))
    reset_spread_pct = float(ema_cfg.get("reset_spread_pct", max_spread_pct * 1.5))
    ema200_flat_tolerance = float(ema_cfg.get("ema200_flat_tolerance", 0.02))
    require_spread_compression = bool(ema_cfg.get("require_spread_compression", True))
    require_price_above_ema9 = bool(ema_cfg.get("require_price_above_ema9", True))

    ema9_rising = ema9 > prev_ema9
    ema200_delta = ema200 - prev_ema200
    if ema200_delta > ema200_flat_tolerance:
        ema200_status = "rising"
    elif ema200_delta < -ema200_flat_tolerance:
        ema200_status = "falling"
    else:
        ema200_status = "flat"
    ema200_flat_rising = ema200_status != "falling"
    if spread_mode in {"percent", "percentage", "percent_of_price", "pct"}:
        spread_ok = spread_pct <= max_spread_pct
    else:
        spread_ok = spread <= max_spread
    spread_compressing = (spread < prev_spread) and (prev_spread <= prev2_spread)
    price_ok = (close >= ema9) if require_price_above_ema9 else True

    rec.update({
        "last_price": round(close, 4),
        "last_bar_utc": fmt_time(timestamps[-1]),
        "last_ema_9": round(ema9, 4),
        "last_ema_200": round(ema200, 4),
        "last_ema_spread": round(spread, 4),
        "last_ema_spread_pct": round(spread_pct, 4),
        "last_ema_spread_mode": spread_mode,
        "last_ema_200_status": ema200_status,
        "last_ema_label": label,
        "last_conditions": {
            "ema9_rising": ema9_rising,
            "ema200_flat_rising": ema200_flat_rising,
            "spread_ok": spread_ok,
            "spread_compressing": spread_compressing,
            "price_above_ema9": price_ok,
        },
        "error": None,
    })

    trigger = ema9_rising and ema200_flat_rising and spread_ok and price_ok
    if require_spread_compression:
        trigger = trigger and spread_compressing

    if trigger:
        if not rec.get("active", False):
            rec["active"] = True
            display_name, sector = display_name_and_sector(name)
            return {
                "sector": sector,
                "symbol": symbol,
                "display_name": display_name,
                "signal": "EMA",
                "timeframe": timeframe_id,
                "price": close,
                "rsi": None,
                "ema_spread": spread,
                "ema_spread_pct": spread_pct,
                "rsi_line": None,
                "ema_line": (
                    f"EMAs: ✅ {label} 9EMA closing on 200EMA · "
                    f"200EMA {ema200_status} · spread {spread_pct:.2f}%"
                    if spread_mode in {"percent", "percentage", "percent_of_price", "pct"}
                    else f"EMAs: ✅ {label} 9EMA closing on 200EMA · 200EMA {ema200_status} · spread ${spread:.2f}"
                ),
                "volume_line": None,
                "volume_ratio": None,
                "detail_line": f"Price: {close:.2f} | Bar: {fmt_time(timestamps[-1])}",
            }
    elif ((spread_pct > reset_spread_pct) if spread_mode in {"percent", "percentage", "percent_of_price", "pct"} else (spread > reset_spread)) or close < ema9 or not ema9_rising:
        rec["active"] = False
        rec.pop("triggered_at_utc", None)
    return None



def ma_strength_timeframe_specs(strength_cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Return configured moving-average strength timeframes.

    Default is daily only: close above the 50-day and 200-day simple moving
    averages. This captures the classic institutional trend filter without
    reintroducing the old 200MA support-retest rule.
    """
    raw = strength_cfg.get("timeframes", [{"id": "1d", "interval": "1d", "range": "2y", "label": "daily", "min_bars": 220}])
    if not isinstance(raw, list):
        raw = [raw]
    defaults: Dict[str, Dict[str, Any]] = {
        "1d": {"id": "1d", "interval": "1d", "range": "2y", "label": "daily", "min_bars": 220},
        "1w": {"id": "1w", "interval": "1wk", "range": "10y", "label": "weekly", "min_bars": 220},
        "1m": {"id": "1m", "interval": "1mo", "range": "20y", "label": "monthly", "min_bars": 220},
    }
    result: Dict[str, Dict[str, Any]] = {}
    for item in raw:
        if isinstance(item, dict):
            tf_id = str(item.get("id") or item.get("timeframe") or item.get("interval") or "1d")
            base = dict(defaults.get(tf_id, {"id": tf_id, "interval": tf_id, "range": "2y", "label": tf_id, "min_bars": 220}))
            base.update(item)
            base["id"] = tf_id
        else:
            tf_id = str(item)
            base = dict(defaults.get(tf_id, {"id": tf_id, "interval": tf_id, "range": "2y", "label": tf_id, "min_bars": 220}))
        result[tf_id] = base
    return result


def ma_strength_is_due(market: str, now_utc: datetime, strength_cfg: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Daily MA-strength checks run once per local trading day unless forced."""
    if os.environ.get("BUTTERFLY_FORCE_MA_STRENGTH", "").lower() in {"1", "true", "yes"}:
        return True
    cfg = cfg or {}
    if signal_runs_every_timeframe(strength_cfg, cfg):
        return market_is_in_check_window(market, now_utc, cfg)
    return daily_rsi_is_due(market, now_utc, strength_cfg, cfg)


def evaluate_ma_strength_signal(
    symbol: str,
    name: str,
    timeframe: str,
    spec: Dict[str, Any],
    timestamps: List[int],
    closes: List[float],
    strength_cfg: Dict[str, Any],
    rec: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    periods = strength_cfg.get("periods", [50, 200])
    if not isinstance(periods, list):
        periods = [50, 200]
    periods = sorted({max(2, int(p)) for p in periods})
    short_period = int(strength_cfg.get("short_period", periods[0] if periods else 50))
    long_period = int(strength_cfg.get("long_period", periods[-1] if periods else 200))
    emit_while_active = bool(strength_cfg.get("emit_while_active", True))
    counts_toward_confluence = bool(strength_cfg.get("counts_toward_confluence", True))

    if len(closes) < max(short_period, long_period):
        raise RuntimeError(f"not enough bars for SMA strength ({short_period}/{long_period})")
    short_values = sma_series(closes, short_period)
    long_values = sma_series(closes, long_period)
    if short_values[-1] is None or long_values[-1] is None:
        raise RuntimeError("latest SMA strength value missing")

    close = float(closes[-1])
    short_ma = float(short_values[-1])
    long_ma = float(long_values[-1])
    above_short = close > short_ma
    above_long = close > long_ma
    short_above_long = short_ma > long_ma
    dist_short_pct = ((close - short_ma) / short_ma * 100.0) if short_ma else 0.0
    dist_long_pct = ((close - long_ma) / long_ma * 100.0) if long_ma else 0.0
    prior_close = float(closes[-2]) if len(closes) >= 2 else None
    prior_long_ma = long_values[-2] if len(long_values) >= 2 else None
    # Keep the daily-200D progress fact separate from the MA-strength signal.
    # It compares the *distance* from the average over five sessions, so an
    # icon reflects a material improvement/deterioration rather than merely
    # being above or below the average on the latest bar.
    prior_distance_long_pct = None
    ma_200_progress = "neutral"
    ma_200_progress_delta_pct_pts = None
    if len(closes) >= 6 and long_values[-6] is not None and float(long_values[-6]):
        prior_distance_long_pct = ((float(closes[-6]) - float(long_values[-6])) / float(long_values[-6]) * 100.0)
        ma_200_progress_delta_pct_pts = dist_long_pct - prior_distance_long_pct
        if ma_200_progress_delta_pct_pts >= 0.25:
            ma_200_progress = "up"
        elif ma_200_progress_delta_pct_pts <= -0.25:
            ma_200_progress = "down"
    if above_long and isinstance(prior_long_ma, (int, float)) and prior_close is not None and prior_close < float(prior_long_ma):
        ma_200_state = "rising_above"
    elif above_long:
        ma_200_state = "above"
    elif prior_distance_long_pct is not None:
        ma_200_state = "rising_toward" if (close > float(closes[-6]) and prior_distance_long_pct is not None and dist_long_pct > prior_distance_long_pct) else "below"
    else:
        ma_200_state = "below"
    trigger = above_short and above_long

    rec.update({
        "last_price": round(close, 4),
        "last_bar_utc": fmt_time(timestamps[-1]),
        f"last_sma_{short_period}": round(short_ma, 4),
        f"last_sma_{long_period}": round(long_ma, 4),
        "last_ma_strength_above_short": above_short,
        "last_ma_strength_above_long": above_long,
        "last_ma_strength_short_above_long": short_above_long,
        "last_ma_strength_distance_short_pct": round(dist_short_pct, 3),
        "last_ma_strength_distance_long_pct": round(dist_long_pct, 3),
        "last_ma_200_state": ma_200_state,
        "last_ma_200_progress": ma_200_progress,
        "last_ma_200_progress_delta_pct_pts": round(ma_200_progress_delta_pct_pts, 3) if ma_200_progress_delta_pct_pts is not None else None,
        "last_conditions": {
            f"price_above_sma{short_period}": above_short,
            f"price_above_sma{long_period}": above_long,
            f"sma{short_period}_above_sma{long_period}": short_above_long,
        },
        "error": None,
    })

    if trigger:
        was_active = bool(rec.get("active", False))
        rec["active"] = True
        if (not was_active) or emit_while_active:
            display_name, sector = display_name_and_sector(name)
            return {
                "sector": sector,
                "symbol": symbol,
                "display_name": display_name,
                "signal": "STRENGTH",
                "timeframe": timeframe,
                "price": close,
                "rsi": None,
                "ema_spread": None,
                "ema_spread_pct": None,
                "volume_ratio": None,
                "rsi_line": None,
                "ema_line": None,
                "volume_line": None,
                "strength_line": (
                    f"Strength: ✅ {spec.get('label', timeframe)} "
                    f"SMA{short_period} ({dist_short_pct:+.1f}%) and "
                    f"SMA{long_period} ({dist_long_pct:+.1f}%)"
                ),
                "detail_line": f"Price: {close:.2f} | Bar: {fmt_time(timestamps[-1])}",
                "counts_toward_confluence": counts_toward_confluence,
            }
    else:
        rec["active"] = False
        rec.pop("triggered_at_utc", None)
    return None


def resample_ohlcv_to_4h(
    timestamps: List[int], closes: List[float], highs: List[float], lows: List[float], volumes: List[float]
) -> Tuple[List[int], List[float], List[float], List[float], List[float]]:
    """Resample regular US-session 1h bars into session-anchored 4h OHLCV bars."""
    market_tz = ZoneInfo("America/New_York")
    session_open_minutes = 9 * 60 + 30
    session_minutes = 6 * 60 + 30
    buckets: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for ts, close, high, low, volume in zip(timestamps, closes, highs, lows, volumes):
        local = datetime.fromtimestamp(int(ts), market_tz)
        offset = local.hour * 60 + local.minute - session_open_minutes
        if offset < 0 or offset >= session_minutes:
            continue
        bucket = (local.date().isoformat(), offset // (4 * 60))
        row = buckets.setdefault(bucket, {"timestamp": int(ts), "close": float(close), "high": float(high), "low": float(low), "volume": 0.0})
        row["timestamp"] = int(ts)
        row["close"] = float(close)
        row["high"] = max(float(row["high"]), float(high))
        row["low"] = min(float(row["low"]), float(low))
        row["volume"] += float(volume)
    ordered = [buckets[key] for key in sorted(buckets)]
    return (
        [int(row["timestamp"]) for row in ordered],
        [float(row["close"]) for row in ordered],
        [float(row["high"]) for row in ordered],
        [float(row["low"]) for row in ordered],
        [float(row["volume"]) for row in ordered],
    )


def volume_daily_is_due(market: str, now_utc: datetime, volume_cfg: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> bool:
    if os.environ.get("BUTTERFLY_FORCE_DAILY_VOLUME", "").lower() in {"1", "true", "yes"}:
        return True
    cfg = cfg or {}
    if signal_runs_every_timeframe(volume_cfg, cfg):
        return market_is_in_check_window(market, now_utc, cfg)
    local_now = local_market_time(market, now_utc)
    if local_now.weekday() >= 5:
        return False
    tolerance = int(volume_cfg.get("daily_check_tolerance_minutes", 12))
    half_day_target = half_day_assessment_time(market, now_utc, cfg)
    if half_day_target and assessment_is_due(half_day_target, local_now, tolerance):
        return True
    checks = volume_cfg.get("daily_check_times_by_market", DEFAULT_DAILY_RSI_CHECKS).get(
        market, DEFAULT_DAILY_RSI_CHECKS.get(market, [])
    )
    now_min = minutes_since_midnight(local_now.time())
    for check in checks:
        target = parse_hhmm(str(check.get("time")))
        target_min = minutes_since_midnight(target)
        if 0 <= now_min - target_min <= tolerance:
            return True
    return False


def evaluate_volume_signal(
    symbol: str,
    name: str,
    timeframe: str,
    spec: Dict[str, Any],
    timestamps: List[int],
    closes: List[float],
    volumes: List[float],
    volume_cfg: Dict[str, Any],
    rec: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    lookback = max(2, int(volume_cfg.get("lookback_bars", 20)))
    min_relative_volume = float(volume_cfg.get("min_relative_volume", 1.8))
    reset_relative_volume_below = float(volume_cfg.get("reset_relative_volume_below", 1.2))
    trend_bars = max(1, int(volume_cfg.get("trend_bars", 3)))
    require_rising_trend = bool(volume_cfg.get("require_rising_trend", True))
    max_price_drop_pct = float(volume_cfg.get("max_price_drop_pct", 1.5))

    if len(volumes) < lookback + 1 or len(closes) < 2:
        raise RuntimeError(f"not enough bars for volume lookback({lookback})")

    current_volume = float(volumes[-1])
    baseline_values = [float(v) for v in volumes[-lookback - 1:-1] if float(v) > 0]
    if not baseline_values:
        raise RuntimeError("volume baseline is zero/missing")
    avg_volume = sum(baseline_values) / len(baseline_values)
    relative_volume = current_volume / avg_volume if avg_volume > 0 else 0.0
    recent = [float(v) for v in volumes[-trend_bars:]] if trend_bars > 1 else [current_volume]
    volume_trend_rising = True if trend_bars <= 1 else all(recent[i] > recent[i - 1] for i in range(1, len(recent)))
    price_change_pct = ((float(closes[-1]) - float(closes[-2])) / float(closes[-2]) * 100.0) if closes[-2] else 0.0
    price_ok = price_change_pct >= -abs(max_price_drop_pct)

    rec.update({
        "last_price": round(float(closes[-1]), 4),
        "last_bar_utc": fmt_time(timestamps[-1]),
        "last_volume": round(current_volume, 2),
        "last_average_volume": round(avg_volume, 2),
        "last_relative_volume": round(relative_volume, 3),
        "last_price_change_pct": round(price_change_pct, 3),
        "last_conditions": {
            "relative_volume_ok": relative_volume >= min_relative_volume,
            "volume_trend_rising": volume_trend_rising,
            "price_not_collapsing": price_ok,
        },
        "error": None,
    })

    trigger = relative_volume >= min_relative_volume and price_ok
    if require_rising_trend:
        trigger = trigger and volume_trend_rising

    if trigger:
        if not rec.get("active", False):
            rec["active"] = True
            display_name, sector = display_name_and_sector(name)
            trend_text = " / trend rising" if volume_trend_rising else ""
            return {
                "sector": sector,
                "symbol": symbol,
                "display_name": display_name,
                "signal": "VOLUME",
                "timeframe": timeframe,
                "price": float(closes[-1]),
                "rsi": None,
                "ema_spread": None,
                "ema_spread_pct": None,
                "volume_ratio": relative_volume,
                "rsi_line": None,
                "ema_line": None,
                "volume_line": f"Volume: ✅ {spec['label']} volume {relative_volume:.1f}x {lookback}-bar average{trend_text}",
                "detail_line": f"Price: {float(closes[-1]):.2f} | Bar: {fmt_time(timestamps[-1])}",
            }
    elif relative_volume <= reset_relative_volume_below:
        rec["active"] = False
        rec.pop("triggered_at_utc", None)
    return None


def process_symbol(
    symbol: str,
    name: str,
    now_dt: datetime,
    now: str,
    cfg: Dict[str, Any],
    rsi_cfg: Dict[str, Any],
    ema_cfg: Dict[str, Any],
    monthly_touch_cfg: Dict[str, Any],
    volume_cfg: Dict[str, Any],
    strength_cfg: Dict[str, Any],
    specs: Dict[str, Dict[str, Any]],
    benchmark_rsi_by_tf: Dict[str, Optional[float]],
    extra_benchmark_rsi_by_symbol_tf: Optional[Dict[str, Dict[str, Optional[float]]]],
    symbol_alerts: Dict[str, Any],
    existing_snapshots: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Process one symbol in isolation so symbols can be fetched concurrently.

    Returns only serializable state deltas. The main thread merges them into the
    shared state file, avoiding concurrent writes/mutations.
    """
    rsi_enabled = bool(rsi_cfg.get("enabled", True))
    rsi_oversold_cfg = rsi_cfg.get("oversold", {}) if isinstance(rsi_cfg.get("oversold", {}), dict) else {}
    rsi_oversold_enabled = rsi_enabled and bool(rsi_oversold_cfg.get("enabled", True))
    ema_enabled = bool(ema_cfg.get("enabled", False))
    monthly_touch_enabled = bool(monthly_touch_cfg.get("enabled", False))
    volume_enabled = bool(volume_cfg.get("enabled", False))
    strength_enabled = bool(strength_cfg.get("enabled", False))
    threshold = float(rsi_cfg.get("threshold", cfg.get("threshold", 36.0)))
    reset_above = float(rsi_cfg.get("reset_above", cfg.get("reset_above", threshold + 3.0)))
    market_hours_enabled = bool(cfg.get("market_hours_enabled", True))
    request_sleep_seconds = float(cfg.get("request_sleep_seconds", 0.0))
    fetch_timeout_seconds = float(cfg.get("fetch_timeout_seconds", 8.0))
    runtime_opt_cfg = cfg.get("runtime_optimization", {}) if isinstance(cfg.get("runtime_optimization", {}), dict) else {}
    canonical_ranges = runtime_opt_cfg.get("canonical_ohlcv_ranges", {}) if isinstance(runtime_opt_cfg.get("canonical_ohlcv_ranges", {}), dict) else {}

    rec_updates: Dict[str, Any] = deepcopy(symbol_alerts)
    messages: List[Dict[str, Any]] = []
    errors: List[str] = []
    local_state: Dict[str, Any] = {"ema_snapshots": {symbol: deepcopy(existing_snapshots)}}
    market = market_for_symbol(symbol)

    if market_hours_enabled and not market_is_in_check_window(market, now_dt, cfg):
        skip_reason = f"{market} market holiday" if market_is_holiday(market, now_dt, cfg) else f"outside {market} market check window"
        for key, rec in rec_updates.items():
            rec.update({"last_skipped_utc": now, "skip_reason": skip_reason})
        return {"symbol": symbol, "alerts": rec_updates, "snapshots": existing_snapshots, "messages": messages, "errors": errors}

    chart_cache: Dict[str, Tuple[List[int], List[float], List[float]]] = {}
    ohlcv_cache: Dict[str, Tuple[List[int], List[float], List[float], List[float], List[float]]] = {}

    # A complete Butterfly List scan evaluates multiple signal families against
    # the same Yahoo bars. Fetch each compatible OHLCV source once per symbol,
    # then derive close/volume views locally. This preserves every timeframe and
    # signal calculation while removing duplicate provider requests that caused
    # scheduled full-list runs to exceed the 120-second cron limit.
    def shared_ohlcv(interval: str, range_value: str, min_bars: int) -> Tuple[List[int], List[float], List[float], List[float], List[float]]:
        interval, range_value = str(interval), str(range_value)
        # 4-hour bars are session-anchored derivatives of 1h source. Fetch that
        # source once and derive locally rather than issuing Yahoo's source call
        # again through fetch_chart_ohlcv("4h", ...).
        if interval == "4h":
            source = shared_ohlcv("1h", "1y", max(int(min_bars) * 4, 900))
            timestamps, closes, highs, lows, volumes = resample_ohlcv_to_4h(*source)
            if len(closes) < int(min_bars):
                raise RuntimeError(f"insufficient 4h bars after resample: {len(closes)} < {min_bars}")
            return timestamps, closes, highs, lows, volumes
        # Use the configured maximum lookback for each provider interval. Every
        # shorter signal view uses this same past-only source, so a symbol makes
        # at most one Yahoo call per interval (4h is derived from 1h). This
        # preserves full-universe coverage and avoids serial 60d/1y/2y duplicate
        # requests that made the 120-second scheduler budget unreliable.
        source_range = str(canonical_ranges.get(interval, range_value))
        exact_key = f"ohlcv|{interval}|{source_range}"
        if exact_key in ohlcv_cache:
            value = ohlcv_cache[exact_key]
            if len(value[1]) < int(min_bars):
                raise RuntimeError(f"insufficient {interval} bars from {source_range}: {len(value[1])} < {min_bars}")
            return value
        value = fetch_chart_ohlcv(symbol, interval, source_range, int(min_bars), fetch_timeout_seconds)
        ohlcv_cache[exact_key] = value
        return value

    def shared_chart(interval: str, range_value: str, min_bars: int) -> Tuple[List[int], List[float], List[float]]:
        timestamps, closes, _highs, _lows, volumes = shared_ohlcv(interval, range_value, min_bars)
        return timestamps, closes, volumes

    if rsi_oversold_enabled:
        daily_due = daily_rsi_is_due(market, now_dt, rsi_cfg, cfg)
        for tf, spec in specs.items():
            key = f"{symbol}|RSI|{tf}"
            legacy_key = f"{symbol}|{tf}"
            rec = rec_updates.setdefault(key, rec_updates.pop(legacy_key, {"active": False}))
            if tf in {"1d", "1w", "1m"} and not daily_due:
                rec.update({
                    "last_skipped_utc": now,
                    "skip_reason": f"{tf} RSI runs once per {market} trading day",
                })
                continue
            try:
                cache_key = f"{spec['interval']}|{spec['range']}"
                if cache_key not in chart_cache:
                    chart_cache[cache_key] = shared_chart(spec["interval"], spec["range"], spec["min_bars"])
                timestamps, closes, volumes = chart_cache[cache_key]
                value = rsi_wilder(closes, 14)
                price = closes[-1]
                bar_time = timestamps[-1]
                rec.update({
                    "last_rsi": round(value, 2),
                    "last_price": round(price, 4),
                    "last_bar_utc": fmt_time(bar_time),
                    "last_checked_utc": now,
                    "error": None,
                })
                if value <= threshold:
                    was_active = bool(rec.get("active", False))
                    if not was_active:
                        rec["active"] = True
                        rec["triggered_at_utc"] = now
                    # With confluence gating enabled, emit RSI as a candidate on
                    # every qualifying run; a later filter only lets it through
                    # when the same symbol also has a fresh EMA/Volume trigger.
                    if (not was_active) or rsi_requires_companion(rsi_cfg):
                        display_name, sector = display_name_and_sector(name)
                        row = {
                            "sector": sector,
                            "symbol": symbol,
                            "display_name": display_name,
                            "signal": "RSI",
                            "timeframe": tf,
                            "price": price,
                            "rsi": value,
                            "ema_spread": None,
                            "ema_spread_pct": None,
                            "volume_ratio": None,
                            "rsi_line": f"RSI: ✅ {spec['label']} RSI(14) {value:.1f} ≤ {threshold:.0f}",
                            "ema_line": None,
                            "volume_line": None,
                            "detail_line": f"Price: {price:.2f} | Bar: {fmt_time(bar_time)}",
                        }
                        messages.append(attach_relative_rsi(row, tf, closes, benchmark_rsi_by_tf, cfg, 14, extra_benchmark_rsi_by_symbol_tf))
                elif value >= reset_above:
                    rec["active"] = False
                    rec.pop("triggered_at_utc", None)
                if request_sleep_seconds > 0:
                    time.sleep(request_sleep_seconds)
            except Exception as exc:
                rec.update({"last_checked_utc": now, "error": str(exc)})
                errors.append(f"{symbol} RSI {tf}: {exc}")

    if rsi_enabled:
        progression_cfg = rsi_cfg.get("progression", {}) if isinstance(rsi_cfg.get("progression", {}), dict) else {}
        if bool(progression_cfg.get("enabled", False)):
            daily_due = daily_rsi_is_due(market, now_dt, rsi_cfg, cfg)
            progression_runs_every_timeframe = signal_runs_every_timeframe(progression_cfg, cfg)
            for tf, spec in rsi_progression_timeframe_specs(rsi_cfg).items():
                key = f"{symbol}|RSI_PROGRESS|{tf}"
                rec = rec_updates.setdefault(key, {"active": False})
                rec["last_checked_utc"] = now
                if tf in {"1d", "1w", "1m"} and not (daily_due or progression_runs_every_timeframe):
                    rec.update({
                        "last_skipped_utc": now,
                        "skip_reason": f"{tf} RSI progression runs once per {market} trading day",
                    })
                    continue
                try:
                    cache_key = f"{spec['interval']}|{spec['range']}"
                    if cache_key not in chart_cache:
                        chart_cache[cache_key] = shared_chart(
                            str(spec["interval"]), str(spec["range"]), int(spec.get("min_bars", 60)),
                        )
                    timestamps, closes, volumes = chart_cache[cache_key]
                    msg = evaluate_rsi_progression_signal(symbol, name, tf, spec, timestamps, closes, rsi_cfg, rec, now)
                    if msg:
                        rec["triggered_at_utc"] = now
                        messages.append(attach_relative_rsi(msg, tf, closes, benchmark_rsi_by_tf, cfg, max(2, int(rsi_cfg.get("period", 14))), extra_benchmark_rsi_by_symbol_tf))
                    if request_sleep_seconds > 0:
                        time.sleep(request_sleep_seconds)
                except Exception as exc:
                    rec.update({"last_checked_utc": now, "error": str(exc)})
                    errors.append(f"{symbol} RSI progression {tf}: {exc}")

    if ema_enabled:
        assessment_label = active_ema_assessment_label(market, now_dt, ema_cfg)
        for ema_spec in ema_timeframe_specs(ema_cfg):
            timeframe_id = ema_spec["id"]
            interval = ema_spec["interval"]
            range_ = ema_spec["range"]
            timeframe_label = ema_spec["label"]
            state_label = ema_state_label(timeframe_id, assessment_label or "capture")
            try:
                cache_key = f"{interval}|{range_}"
                if cache_key not in chart_cache:
                    chart_cache[cache_key] = shared_chart(interval, range_, 200)
                timestamps, closes, volumes = chart_cache[cache_key]
                ema9_values = ema_series(closes, 9)
                ema200_values = ema_series(closes, 200)
                if timeframe_id == "1h" and ema9_values[-1] is not None and ema200_values[-1] is not None:
                    update_ema_snapshot(local_state, symbol, now, timestamps[-1], closes[-1], float(ema9_values[-1]), float(ema200_values[-1]))
                if assessment_label:
                    key = f"{symbol}|EMA|{state_label}"
                    rec = rec_updates.setdefault(key, {"active": False})
                    rec["last_checked_utc"] = now
                    display_label = ema_display_label(timeframe_label, assessment_label)
                    msg = evaluate_ema_signal(symbol, name, timestamps, closes, ema_cfg, display_label, rec, timeframe_id)
                    if msg:
                        rec["triggered_at_utc"] = now
                        messages.append(attach_relative_rsi(msg, timeframe_id, closes, benchmark_rsi_by_tf, cfg, max(2, int(rsi_cfg.get("period", 14))), extra_benchmark_rsi_by_symbol_tf))
                if request_sleep_seconds > 0:
                    time.sleep(request_sleep_seconds)
            except Exception as exc:
                key = f"{symbol}|EMA|{state_label}"
                rec = rec_updates.setdefault(key, {"active": False})
                record_check_exception(rec, errors, now, f"{symbol} EMA {timeframe_id}", exc)

    if monthly_touch_enabled:
        for tf, touch_spec in ema_touch_timeframe_specs(monthly_touch_cfg).items():
            key = f"{symbol}|EMA|9ema_touch|{tf}"
            legacy_key = f"{symbol}|EMA|monthly_9ema_touch" if tf == "1m" else None
            rec = rec_updates.setdefault(key, rec_updates.pop(legacy_key, {"active": False}) if legacy_key else {"active": False})
            rec["last_checked_utc"] = now
            if not monthly_ema_touch_is_due(market, now_dt, monthly_touch_cfg, cfg, tf):
                rec.update({
                    "last_skipped_utc": now,
                    "skip_reason": f"{tf} 9EMA touch not due",
                })
                continue
            try:
                interval = str(touch_spec.get("interval", "1mo"))
                range_ = str(touch_spec.get("range", "10y"))
                period = max(2, int(monthly_touch_cfg.get("period", 9)))
                min_bars = max(period + 1, int(touch_spec.get("min_bars", monthly_touch_cfg.get("min_bars", period + 1))))
                cache_key = f"ohlcv|{interval}|{range_}"
                if cache_key not in ohlcv_cache:
                    ohlcv_cache[cache_key] = shared_ohlcv(interval, range_, min_bars)
                timestamps, closes, highs, lows, volumes = ohlcv_cache[cache_key]
                msg = evaluate_monthly_ema_touch_signal(
                    symbol, name, timestamps, closes, highs, lows, monthly_touch_cfg, rec, tf, str(touch_spec.get("label", tf))
                )
                if msg:
                    rec["triggered_at_utc"] = now
                    messages.append(attach_relative_rsi(msg, tf, closes, benchmark_rsi_by_tf, cfg, max(2, int(rsi_cfg.get("period", 14))), extra_benchmark_rsi_by_symbol_tf))
                if request_sleep_seconds > 0:
                    time.sleep(request_sleep_seconds)
            except Exception as exc:
                rec.update({"last_checked_utc": now, "error": str(exc)})
                errors.append(f"{symbol} 9EMA touch {tf}: {exc}")


    if strength_enabled:
        strength_due = ma_strength_is_due(market, now_dt, strength_cfg, cfg)
        for tf, spec in ma_strength_timeframe_specs(strength_cfg).items():
            key = f"{symbol}|MA_STRENGTH|{tf}"
            rec = rec_updates.setdefault(key, {"active": False})
            rec["last_checked_utc"] = now
            if tf in {"1d", "1w", "1m"} and not strength_due:
                rec.update({
                    "last_skipped_utc": now,
                    "skip_reason": f"{tf} MA strength runs once per {market} trading day",
                })
                continue
            try:
                interval = str(spec.get("interval", tf))
                range_ = str(spec.get("range", "2y"))
                periods = strength_cfg.get("periods", [50, 200])
                if not isinstance(periods, list):
                    periods = [50, 200]
                min_bars = max(int(spec.get("min_bars", 220)), max(int(p) for p in periods))
                cache_key = f"{interval}|{range_}"
                if cache_key not in chart_cache:
                    chart_cache[cache_key] = shared_chart(interval, range_, min_bars)
                timestamps, closes, volumes = chart_cache[cache_key]
                msg = evaluate_ma_strength_signal(symbol, name, tf, spec, timestamps, closes, strength_cfg, rec)
                if msg:
                    rec["triggered_at_utc"] = now
                    messages.append(attach_relative_rsi(msg, tf, closes, benchmark_rsi_by_tf, cfg, max(2, int(rsi_cfg.get("period", 14))), extra_benchmark_rsi_by_symbol_tf))
                if request_sleep_seconds > 0:
                    time.sleep(request_sleep_seconds)
            except Exception as exc:
                record_check_exception(rec, errors, now, f"{symbol} MA strength {tf}", exc)

    if volume_enabled:
        volume_timeframes = volume_cfg.get("timeframes", ["1h", "1d"])
        if not isinstance(volume_timeframes, list):
            volume_timeframes = ["1h", "1d"]
        daily_volume_due = volume_daily_is_due(market, now_dt, volume_cfg, cfg)
        lookback = max(2, int(volume_cfg.get("lookback_bars", 20)))
        for tf in volume_timeframes:
            if tf not in specs:
                continue
            spec = specs[tf]
            key = f"{symbol}|VOLUME|{tf}"
            rec = rec_updates.setdefault(key, {"active": False})
            rec["last_checked_utc"] = now
            if tf in {"1d", "1w", "1m"} and not daily_volume_due:
                rec.update({
                    "last_skipped_utc": now,
                    "skip_reason": f"{tf} Volume runs once per {market} trading day",
                })
                continue
            try:
                cache_key = f"{spec['interval']}|{spec['range']}"
                if cache_key not in chart_cache:
                    min_bars = max(int(spec["min_bars"]), lookback + 1)
                    chart_cache[cache_key] = shared_chart(spec["interval"], spec["range"], min_bars)
                timestamps, closes, volumes = chart_cache[cache_key]
                msg = evaluate_volume_signal(symbol, name, tf, spec, timestamps, closes, volumes, volume_cfg, rec)
                if msg:
                    rec["triggered_at_utc"] = now
                    messages.append(attach_relative_rsi(msg, tf, closes, benchmark_rsi_by_tf, cfg, max(2, int(rsi_cfg.get("period", 14))), extra_benchmark_rsi_by_symbol_tf))
                if request_sleep_seconds > 0:
                    time.sleep(request_sleep_seconds)
            except Exception as exc:
                rec.update({"last_checked_utc": now, "error": str(exc)})
                errors.append(f"{symbol} Volume {tf}: {exc}")

    return {
        "symbol": symbol,
        "alerts": rec_updates,
        "snapshots": local_state.get("ema_snapshots", {}).get(symbol, existing_snapshots),
        "messages": messages,
        "errors": errors,
    }


def previous_trading_day(market: str, event_day: date, cfg: Dict[str, Any]) -> date:
    holiday_dates = market_holiday_dates(cfg, market)
    candidate = event_day - timedelta(days=1)
    while candidate.weekday() >= 5 or candidate.isoformat() in holiday_dates:
        candidate -= timedelta(days=1)
    return candidate


def schedule_events_for_market(cfg: Dict[str, Any], market: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for holiday in sorted(market_holiday_dates(cfg, market)):
        events.append({"market": market, "date": holiday, "type": "holiday", "label": "full market holiday"})
    for day, item in sorted(market_half_days(cfg, market).items()):
        label = str(item.get("label", "half day / early close"))
        close_time = str(item.get("close", "13:00"))
        events.append({"market": market, "date": day, "type": "half_day", "label": label, "close": close_time})
    return sorted(events, key=lambda item: (item["date"], item["market"], item["type"]))


def market_schedule_notice_is_due(market: str, now_utc: datetime, notice_cfg: Dict[str, Any], cfg: Dict[str, Any]) -> bool:
    """Return True only inside the configured schedule-notice delivery window."""
    if os.environ.get("BUTTERFLY_FORCE_MARKET_NOTICE", "").lower() in {"1", "true", "yes"}:
        return True
    if not market_is_in_check_window(market, now_utc, cfg):
        return False
    local_now = local_market_time(market, now_utc)
    tolerance = int(notice_cfg.get("delivery_tolerance_minutes", 12))
    times_by_market = notice_cfg.get("delivery_times_by_market", {})
    if not isinstance(times_by_market, dict):
        times_by_market = {}
    raw_times = times_by_market.get(market, notice_cfg.get("delivery_times", []))
    if not raw_times:
        return True
    if not isinstance(raw_times, list):
        raw_times = [raw_times]
    for item in raw_times:
        target_value = item.get("time") if isinstance(item, dict) else item
        if target_value and assessment_is_due(parse_hhmm(str(target_value)), local_now, tolerance):
            return True
    return False


def generate_market_schedule_notices(cfg: Dict[str, Any], state: Dict[str, Any], now_dt: datetime) -> List[str]:
    notice_cfg = cfg.get("market_schedule_notices", {}) if isinstance(cfg.get("market_schedule_notices", {}), dict) else {}
    if notice_cfg.get("enabled", True) is False:
        return []
    sent = state.setdefault("market_schedule_notices_sent", {})
    messages: List[str] = []
    markets = set(cfg.get("market_holidays", {}).keys()) | set(cfg.get("market_half_days", {}).keys())
    for market in sorted(markets):
        local_now = local_market_time(market, now_dt)
        if local_now.weekday() >= 5 or market_is_holiday(market, now_dt, cfg):
            continue
        if not market_schedule_notice_is_due(market, now_dt, notice_cfg, cfg):
            continue
        for event in schedule_events_for_market(cfg, market):
            event_day = date.fromisoformat(str(event["date"]))
            if local_now.date() != previous_trading_day(market, event_day, cfg):
                continue
            key = f"{market}|{event['date']}|{event['type']}|notice"
            if sent.get(key):
                continue
            if event["type"] == "holiday":
                messages.append(
                    f"🦋 Butterfly Market Notice\n"
                    f"{market}: upcoming full market holiday ({event['date']}).\n"
                    f"Butterfly will stay silent for {market} tickers on the holiday."
                )
            else:
                close_time = event.get("close", "13:00")
                messages.append(
                    f"🦋 Butterfly Market Notice\n"
                    f"{market}: upcoming half day / early close ({event['date']}) — core session closes {close_time} local time.\n"
                    f"Butterfly will only run {market} alerts during the active session."
                )
            sent[key] = now_dt.strftime("%Y-%m-%d %H:%M UTC")
    return messages


def main() -> int:
    started = time.monotonic()
    cfg = load_json(CONFIG_PATH, {})
    promotion_messages = auto_promote_prospective_listings(cfg)
    signals = cfg.get("signals", {}) if isinstance(cfg.get("signals", {}), dict) else {}
    rsi_cfg = signals.get("rsi", {}) if isinstance(signals.get("rsi", {}), dict) else {}
    ema_cfg = signals.get("ema", {}) if isinstance(signals.get("ema", {}), dict) else {}
    monthly_touch_cfg = signals.get("monthly_ema_touch", {}) if isinstance(signals.get("monthly_ema_touch", {}), dict) else {}
    volume_cfg = signals.get("volume", {}) if isinstance(signals.get("volume", {}), dict) else {}
    strength_cfg = signals.get("moving_average_strength", {}) if isinstance(signals.get("moving_average_strength", {}), dict) else {}

    rsi_enabled = bool(rsi_cfg.get("enabled", True))
    rsi_oversold_cfg = rsi_cfg.get("oversold", {}) if isinstance(rsi_cfg.get("oversold", {}), dict) else {}
    rsi_oversold_enabled = rsi_enabled and bool(rsi_oversold_cfg.get("enabled", True))
    ema_enabled = bool(ema_cfg.get("enabled", False))
    monthly_touch_enabled = bool(monthly_touch_cfg.get("enabled", False))
    volume_enabled = bool(volume_cfg.get("enabled", False))
    strength_enabled = bool(strength_cfg.get("enabled", False))
    threshold = float(rsi_cfg.get("threshold", cfg.get("threshold", 36.0)))
    reset_above = float(rsi_cfg.get("reset_above", cfg.get("reset_above", threshold + 3.0)))
    max_workers = max(1, int(cfg.get("max_workers", 24)))
    tickers = normalize_tickers(cfg)
    if not tickers:
        print("Butterfly has no tickers configured.")
        return 0

    state = load_json(STATE_PATH, {"alerts": {}})
    alerts_state: Dict[str, Any] = state.setdefault("alerts", {})
    specs = {
        "30m": {"interval": "30m", "range": "60d", "label": "30-minute", "min_bars": 60},
        "1h": {"interval": "1h", "range": "60d", "label": "1-hour", "min_bars": 60},
        "4h": {"interval": "4h", "range": "1y", "label": "4-hour", "min_bars": 60},
        "1d": {"interval": "1d", "range": "2y", "label": "daily", "min_bars": 60},
        "1w": {"interval": "1wk", "range": "10y", "label": "weekly", "min_bars": 60},
        "1m": {"interval": "1mo", "range": "20y", "label": "monthly", "min_bars": 60},
    }
    valid_keys = set()
    # Preserve RSI debounce records even when RSI is temporarily paused, so
    # re-enabling the layer does not cause a fresh-alert flood from old signals.
    if isinstance(rsi_cfg, dict):
        if rsi_oversold_enabled:
            valid_keys.update({f"{symbol}|RSI|{tf}" for symbol in tickers for tf in specs})
            valid_keys.update({f"{symbol}|{tf}" for symbol in tickers for tf in specs})
        progression_cfg = rsi_cfg.get("progression", {}) if isinstance(rsi_cfg.get("progression", {}), dict) else {}
        if bool(progression_cfg.get("enabled", False)):
            progression_specs = rsi_progression_timeframe_specs(rsi_cfg)
            valid_keys.update({f"{symbol}|RSI_PROGRESS|{tf}" for symbol in tickers for tf in progression_specs})
    if ema_enabled:
        ema_specs = ema_timeframe_specs(ema_cfg)
        for symbol in tickers:
            market = market_for_symbol(symbol)
            for item in ema_cfg.get("assessment_times_by_market", DEFAULT_EMA_ASSESSMENTS).get(market, DEFAULT_EMA_ASSESSMENTS.get(market, [])):
                assessment_label = str(item.get('label', item.get('time')))
                for ema_spec in ema_specs:
                    valid_keys.add(f"{symbol}|EMA|{ema_state_label(ema_spec['id'], assessment_label)}")
            if signal_runs_every_timeframe(ema_cfg, cfg):
                continuous_label = str(ema_cfg.get("continuous_assessment_label", "continuous"))
                for ema_spec in ema_specs:
                    valid_keys.add(f"{symbol}|EMA|{ema_state_label(ema_spec['id'], continuous_label)}")
            forced = os.environ.get("BUTTERFLY_FORCE_EMA_ASSESSMENT")
            if forced:
                for ema_spec in ema_specs:
                    valid_keys.add(f"{symbol}|EMA|{ema_state_label(ema_spec['id'], forced)}")
    if monthly_touch_enabled:
        touch_specs = ema_touch_timeframe_specs(monthly_touch_cfg)
        valid_keys.update({f"{symbol}|EMA|9ema_touch|{tf}" for symbol in tickers for tf in touch_specs})
        valid_keys.update({f"{symbol}|EMA|monthly_9ema_touch" for symbol in tickers})
    if strength_enabled:
        strength_specs = ma_strength_timeframe_specs(strength_cfg)
        valid_keys.update({f"{symbol}|MA_STRENGTH|{tf}" for symbol in tickers for tf in strength_specs})
    if volume_enabled:
        volume_timeframes = volume_cfg.get("timeframes", ["1h", "1d"])
        if not isinstance(volume_timeframes, list):
            volume_timeframes = ["1h", "1d"]
        valid_keys.update({f"{symbol}|VOLUME|{tf}" for symbol in tickers for tf in volume_timeframes if tf in specs})
    for old_key in list(alerts_state):
        if old_key not in valid_keys:
            alerts_state.pop(old_key, None)

    messages: List[Dict[str, Any]] = []
    errors: List[str] = []
    replay_cutoff = historical_cutoff_utc()
    now_dt = replay_cutoff if replay_cutoff is not None else datetime.now(timezone.utc)
    now = now_dt.strftime("%Y-%m-%d %H:%M UTC")
    dry_run = os.environ.get("BUTTERFLY_DRY_RUN", "").lower() in {"1", "true", "yes"}
    active_markets = active_markets_for_tickers(tickers, now_dt, cfg)
    selected_tickers, selection_stats = optimized_ticker_selection(tickers, cfg, alerts_state, now_dt)
    # Completeness is non-negotiable: each active scheduled run evaluates the
    # entire Butterfly List before results are ranked. Cooldown batching below
    # protects the upstream provider without applying a symbol cap.
    if len(selected_tickers) != len(tickers) or set(selected_tickers) != set(tickers):
        raise RuntimeError("Butterfly full-list selection invariant failed")
    benchmark_rsi_by_tf, benchmark_errors = build_relative_rsi_benchmark_map(
        cfg,
        rsi_cfg,
        ema_cfg,
        monthly_touch_cfg,
        volume_cfg,
        specs,
        float(cfg.get("fetch_timeout_seconds", 8.0)),
        strength_cfg,
    )
    errors.extend(benchmark_errors)
    extra_benchmark_rsi_by_symbol_tf: Dict[str, Dict[str, Optional[float]]] = {}
    for extra_symbol in relative_rsi_extra_benchmark_symbols(cfg):
        extra_map, extra_errors = build_relative_rsi_benchmark_map(
            cfg,
            rsi_cfg,
            ema_cfg,
            monthly_touch_cfg,
            volume_cfg,
            specs,
            float(cfg.get("fetch_timeout_seconds", 8.0)),
            strength_cfg,
            extra_symbol,
        )
        extra_benchmark_rsi_by_symbol_tf[extra_symbol] = extra_map
        errors.extend(extra_errors)

    notice_messages = generate_market_schedule_notices(cfg, state, now_dt)
    notice_cfg = cfg.get("market_schedule_notices", {}) if isinstance(cfg.get("market_schedule_notices", {}), dict) else {}
    delivered_notices = promotion_messages + notice_messages
    if notice_messages and bool(notice_cfg.get("notice_only_run", False)):
        duration = round(time.monotonic() - started, 2)
        state["last_run_utc"] = now
        state["last_run_duration_seconds"] = duration
        state["last_run_symbol_count"] = len(selected_tickers)
        state["last_run_universe_symbol_count"] = len(tickers)
        state["last_run_selection"] = selection_stats
        state["last_run_max_workers"] = max_workers
        if not dry_run:
            save_json(STATE_PATH, state)
        print("\n\n".join(delivered_notices))
        return 0

    opt_cfg = cfg.get("runtime_optimization", {}) if isinstance(cfg.get("runtime_optimization", {}), dict) else {}
    batch_size = max(1, int(opt_cfg.get("batch_size", len(selected_tickers) or 1)))
    batch_cooldown_seconds = max(0.0, float(opt_cfg.get("batch_cooldown_seconds", 0.0)))
    selected_items = list(selected_tickers.items())
    ema_snapshots = state.setdefault("ema_snapshots", {})
    selection_stats["batches_total"] = (len(selected_items) + batch_size - 1) // batch_size
    selection_stats["batches_completed"] = 0
    for batch_start in range(0, len(selected_items), batch_size):
        batch = selected_items[batch_start:batch_start + batch_size]
        with ThreadPoolExecutor(max_workers=min(max_workers, len(batch))) as executor:
            futures = []
            for symbol, name in batch:
                prefix = f"{symbol}|"
                symbol_alerts = {k: deepcopy(v) for k, v in alerts_state.items() if k.startswith(prefix)}
                futures.append(executor.submit(
                    process_symbol,
                    symbol,
                    name,
                    now_dt,
                    now,
                    cfg,
                    rsi_cfg,
                    ema_cfg,
                    monthly_touch_cfg,
                    volume_cfg,
                    strength_cfg,
                    specs,
                    benchmark_rsi_by_tf,
                    extra_benchmark_rsi_by_symbol_tf,
                    symbol_alerts,
                    ema_snapshots.get(symbol, []),
                ))
            for future in as_completed(futures):
                try:
                    result = future.result()
                except Exception as exc:
                    errors.append(f"worker failure: {exc}")
                    continue
                symbol = result["symbol"]
                for key, rec in result["alerts"].items():
                    alerts_state[key] = rec
                ema_snapshots[symbol] = result["snapshots"]
                messages.extend(result["messages"])
                errors.extend(result["errors"])
        selection_stats["batches_completed"] += 1
        if batch_cooldown_seconds and batch_start + batch_size < len(selected_items):
            time.sleep(batch_cooldown_seconds)

    prefilter_messages = list(messages)
    messages = filter_rsi_without_companion(messages, rsi_cfg)
    messages = filter_relative_rsi_gate(messages, cfg)
    messages = filter_min_passing_elements(messages, cfg)
    messages = attach_upcoming_earnings(messages, cfg, now_dt)

    duration = round(time.monotonic() - started, 2)
    state["last_run_utc"] = now
    state["last_run_duration_seconds"] = duration
    state["last_run_symbol_count"] = len(selected_tickers)
    state["last_run_universe_symbol_count"] = len(tickers)
    state["last_run_selection"] = selection_stats
    state["last_run_max_workers"] = max_workers
    run_summary = build_run_summary(
        state,
        alerts_state,
        now,
        duration,
        len(selected_tickers),
        len(tickers),
        selection_stats,
        selected_tickers,
        messages,
        prefilter_messages,
        errors,
        cfg,
    )
    audit_result = append_opportunity_audit_log(state, messages, cfg, now, dry_run)
    run_summary["opportunity_audit"] = audit_result
    if not dry_run:
        save_json(STATE_PATH, state)
        # Companion dashboard publishing is best-effort and cannot affect monitor
        # state, alert delivery, or the held RSI snapshot when rendering fails.
        try:
            leads_output = os.environ.get("BUTTERFLY_LEADS_OUTPUT")
            if leads_output:
                from leads_renderer import render_signal_leads
                render_signal_leads(state, Path(leads_output))
        except Exception as exc:
            print(f"Signal Leads dashboard render failed: {exc}", file=sys.stderr)

    delivered_notices = promotion_messages + notice_messages
    # Routine summaries only print during active markets unless
    # explicitly requested or manually dry-run.
    emit_run_summary = bool(cfg.get("emit_run_summary", False)) and (
        bool(active_markets)
        or dry_run
        or bool(cfg.get("emit_run_summary_outside_market", False))
    )
    # Do not emit
    # a routine run summary for below-threshold passes like `pass 1/1 · alerts 0`;
    # keep those in state and only report when there is a deliverable alert, a
    # diagnostic error, a notice, or an explicit manual/debug heartbeat.
    summary_has_deliverable = (
        bool(messages)
        or bool(delivered_notices)
        or int(run_summary.get("alert_eligible_symbol_count", 0)) > 0
        or int(run_summary.get("errors_count", 0)) > 0
    )
    if emit_run_summary and not (summary_has_deliverable or dry_run or bool(cfg.get("emit_empty_run_summaries", False))):
        emit_run_summary = False
    # Live delivery is deliberately restricted to one evidence-weighted Top-12 list.
    # Full eligible opportunities remain archived for reports/research; no verbose
    # alert blocks, notices, or diagnostic summaries are sent with a scan result.
    printed_blocks: List[str] = [block for block in [format_top_six(run_summary)] if block]
    if printed_blocks:
        print("\n\n".join(printed_blocks))
    elif errors and len(errors) >= max(3, len(tickers)):
        print("Butterfly data warning: many symbols failed — " + "; ".join(errors[:8]))
    elif not delivered_notices and active_markets and bool(cfg.get("emit_no_fresh_opportunities", False)):
        active_signals = []
        if rsi_enabled:
            active_signals.append("RSI")
        if ema_enabled:
            active_signals.append("EMA")
        if monthly_touch_enabled and not ema_enabled:
            active_signals.append("EMA")
        if volume_enabled:
            active_signals.append("Volume")
        signal_label = "/".join(active_signals) if active_signals else "signal"
        market_label = "/".join(active_markets)
        market_word = "markets" if len(active_markets) > 1 else "market"
        print(f"🦋 Butterfly: no fresh {signal_label} opportunities this run — {market_label} {market_word} active.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
