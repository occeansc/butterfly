#!/usr/bin/env python3
"""Generate the isolated Butterfly Treasure Hunt RSI-proximity research report.

This is deliberately separate from momentum qualification, live Top-12 ranking, and
leadership reports. It uses only bars available at report generation and regular
Yahoo chart sessions (includePrePost=false via Yahoo chart data).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import html
import json
import math
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / 'config.json'
TREASURE_CONFIG_PATH = BASE / 'settings.json'
sys.path.insert(0, str(BASE))
import market as butterfly  # noqa: E402
from renderer import render_dashboard  # noqa: E402
from earnings import upcoming_earnings  # noqa: E402


def read_json(path: Path) -> Dict[str, Any]:
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError(f'{path} must contain a JSON object')
    return value


def snapshot_date(as_of: Optional[str], local_now: datetime) -> date:
    """Use the stated snapshot date for the earnings look-ahead when available."""
    if as_of:
        try:
            return date.fromisoformat(str(as_of)[:10])
        except ValueError:
            pass
    return local_now.date()


def category_universe(cfg: Dict[str, Any]) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
    """Return all configured, non-excluded Butterfly symbols and their source categories."""
    inactive = cfg.get('inactive_symbols', {})
    excluded = {str(symbol).upper().strip() for symbol in (inactive.keys() if isinstance(inactive, dict) else inactive if isinstance(inactive, list) else [])}
    raw_excluded = cfg.get('excluded_symbols', [])
    excluded.update(str(symbol).upper().strip() for symbol in (raw_excluded.keys() if isinstance(raw_excluded, dict) else raw_excluded if isinstance(raw_excluded, list) else []))
    names: Dict[str, str] = {}
    sectors: Dict[str, List[str]] = defaultdict(list)
    for symbol, name in (cfg.get('tickers') or {}).items():
        symbol = str(symbol).upper().strip()
        if symbol:
            names[symbol] = str(name or symbol)
            sectors[symbol].append('Core Watchlist')
    for sector, members in (cfg.get('categories') or {}).items():
        if isinstance(members, dict):
            iterator = members.items()
        elif isinstance(members, list):
            iterator = ((item, item) for item in members)
        else:
            continue
        for symbol, name in iterator:
            symbol = str(symbol).upper().strip()
            if not symbol:
                continue
            names.setdefault(symbol, str(name or symbol))
            sectors[symbol].append(str(sector))
    names = {symbol: name for symbol, name in names.items() if symbol not in excluded}
    return names, {symbol: sorted(set(values)) for symbol, values in sectors.items() if symbol in names}


def is_real_estate(symbol: str, name: str, categories: Iterable[str]) -> bool:
    text = ' '.join([symbol, name, *categories]).lower()
    return any(term in text for term in ('real estate', 'reit', 'realty', 'property trust'))


def aggregate_calendar_months(timestamps: List[int], closes: List[float], months_per_bar: int) -> Tuple[List[int], List[float]]:
    """Aggregate monthly bars into configurable calendar-month blocks using each block's last close."""
    if months_per_bar < 1 or 12 % months_per_bar:
        raise ValueError('aggregate_calendar_months must be a positive divisor of 12')
    grouped: Dict[Tuple[int, int], Tuple[int, float]] = {}
    for ts, close in zip(timestamps, closes):
        local = datetime.fromtimestamp(ts, timezone.utc)
        bucket = (local.year, ((local.month - 1) // months_per_bar) + 1)
        grouped[bucket] = (ts, close)
    ordered = [grouped[key] for key in sorted(grouped)]
    return [item[0] for item in ordered], [item[1] for item in ordered]


def aggregate_calendar_weeks(timestamps: List[int], closes: List[float]) -> Tuple[List[int], List[float]]:
    """Build weekly closes from regular daily bars, including the latest daily close."""
    market_tz = ZoneInfo('America/New_York')
    grouped: Dict[Tuple[int, int], Tuple[int, float]] = {}
    for ts, close in zip(timestamps, closes):
        local = datetime.fromtimestamp(int(ts), market_tz)
        iso = local.isocalendar()
        grouped[(iso.year, iso.week)] = (int(ts), float(close))
    ordered = [grouped[key] for key in sorted(grouped)]
    return [item[0] for item in ordered], [item[1] for item in ordered]


def aggregate_intraday_hours(timestamps: List[int], closes: List[float], hours_per_bar: int) -> Tuple[List[int], List[float]]:
    """Resample regular US-session closes into session-anchored N-hour closing bars."""
    if hours_per_bar < 1 or 24 % hours_per_bar:
        raise ValueError('resample_hours must be a positive divisor of 24')
    market_tz = ZoneInfo('America/New_York')
    session_open_minutes = 9 * 60 + 30
    session_minutes = 6 * 60 + 30
    buckets: Dict[Tuple[str, int], Tuple[int, float]] = {}
    for ts, close in zip(timestamps, closes):
        local = datetime.fromtimestamp(int(ts), market_tz)
        minute_of_day = local.hour * 60 + local.minute
        offset = minute_of_day - session_open_minutes
        if offset < 0 or offset >= session_minutes:
            continue
        bucket = (local.date().isoformat(), offset // (hours_per_bar * 60))
        buckets[bucket] = (int(ts), float(close))
    ordered = [buckets[key] for key in sorted(buckets)]
    return [item[0] for item in ordered], [item[1] for item in ordered]


def pct_change(old: Optional[float], new: Optional[float]) -> Optional[float]:
    if old in (None, 0) or new is None:
        return None
    return (float(new) / float(old) - 1.0) * 100.0


def moving_average_200_context(closes: List[float]) -> Optional[Dict[str, Any]]:
    """Return factual daily-200SMA context without making it a BTH qualifier.

    A crossover means the latest close moved from below the prior day's 200SMA
    to at/above today's 200SMA. "Rising toward" requires both a positive
    five-session price move and a narrower below-200SMA gap than five sessions
    earlier; a one-day bounce alone is not enough.
    """
    if len(closes) < 201:
        return None
    latest = float(closes[-1])
    sma_200 = sum(float(value) for value in closes[-200:]) / 200.0
    prior_close = float(closes[-2])
    prior_sma_200 = sum(float(value) for value in closes[-201:-1]) / 200.0
    distance = pct_change(sma_200, latest)
    if distance is None:
        return None
    prior_distance = None
    progress = 'neutral'
    progress_delta = None
    if len(closes) >= 205:
        prior_sma = sum(float(value) for value in closes[-205:-5]) / 200.0
        prior_distance = pct_change(prior_sma, float(closes[-6]))
        if prior_distance is not None:
            progress_delta = distance - prior_distance
            # Avoid turning negligible five-session changes into directional claims.
            if progress_delta >= 0.25:
                progress = 'up'
            elif progress_delta <= -0.25:
                progress = 'down'
    if latest >= sma_200 and prior_close < prior_sma_200:
        state = 'rising_above'
    elif latest >= sma_200:
        state = 'above'
    elif latest > float(closes[-6]) and prior_distance is not None and distance > prior_distance:
        state = 'rising_toward'
    else:
        state = 'below'
    return {
        'state': state,
        'progress': progress,
        'progress_delta_pct_pts': round(progress_delta, 2) if progress_delta is not None else None,
        'sma_200': round(sma_200, 2),
        'distance_pct': round(distance, 2),
    }


def fetch_market_pulse(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Fetch a compact, regular-session benchmark context without gating BTH research."""
    cfg = settings.get('market_pulse') or {}
    if not cfg.get('enabled', True):
        return {'available': False, 'reason': 'Market context is disabled.'}
    symbol = str(cfg.get('symbol') or '^GSPC')
    label = str(cfg.get('label') or 'S&P 500')
    try:
        timestamps, closes, _ = butterfly.fetch_chart(
            symbol,
            '1d',
            str(cfg.get('range') or '2y'),
            int(cfg.get('min_bars') or 201),
            float(settings['request_timeout_seconds']),
        )
        if len(closes) < 201:
            raise ValueError(f'insufficient daily bars: {len(closes)}')
        close = float(closes[-1])
        sma_200 = sum(float(value) for value in closes[-200:]) / 200.0
        return {
            'available': True,
            'symbol': symbol,
            'label': label,
            'close': round(close, 2),
            'daily_change_pct': round(pct_change(closes[-2], close), 2),
            'sma_200': round(sma_200, 2),
            'distance_200d_pct': round(pct_change(sma_200, close), 2),
            'month_change_pct': round(pct_change(closes[-22], close), 2),
            'as_of_utc': datetime.fromtimestamp(timestamps[-1], timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
            'source': 'Yahoo Finance · regular-session daily chart',
        }
    except Exception as exc:
        return {
            'available': False,
            'label': label,
            'reason': f'{type(exc).__name__}: {exc}'[:180],
            'source': 'Yahoo Finance · regular-session daily chart',
        }


def condition(rsi: float, target: float, above: float, below: float) -> Optional[str]:
    if rsi < target - below or rsi > target + above:
        return None
    if rsi < target:
        return 'Slightly below target'
    if rsi == target:
        return 'At target'
    return 'Near target from above'


def snapshot_symbol(
    symbol: str, name: str, categories: List[str], periods: List[str], settings: Dict[str, Any], fixture: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    rsi_cfg = settings['rsi']
    period_cfg = settings['period_timeframes']
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    source_cache: Dict[Tuple[str, str], Tuple[List[int], List[float]]] = {}

    def cached_source(interval: str, range_: str, min_bars: int) -> Tuple[List[int], List[float]]:
        key = (interval, range_)
        if key not in source_cache:
            timestamps, closes, _ = butterfly.fetch_chart(
                symbol, interval, range_, min_bars, float(settings['request_timeout_seconds'])
            )
            source_cache[key] = (timestamps, closes)
        timestamps, closes = source_cache[key]
        if len(closes) < min_bars:
            raise ValueError(f'insufficient source bars: {len(closes)} < {min_bars}')
        return timestamps, closes

    # This daily trend context is attached to every eligible RSI row, regardless
    # of the timeframe that surfaced it. A missing/young series never suppresses
    # an otherwise valid RSI candidate.
    ma_200: Optional[Dict[str, Any]] = None
    try:
        if fixture is not None:
            daily_closes = [float(value) for value in fixture.get(symbol, {}).get('daily', [])]
        else:
            daily_tf = period_cfg['daily']
            _, daily_closes = cached_source(
                str(daily_tf['interval']), str(daily_tf['range']), 201
            )
        ma_200 = moving_average_200_context(daily_closes)
    except Exception:
        pass

    for period_name in periods:
        tf = period_cfg[period_name]
        try:
            if fixture is not None:
                fixture_period = 'daily' if tf.get('derive_from_daily') else period_name
                series = fixture.get(symbol, {}).get(fixture_period)
                if not series:
                    raise ValueError('fixture series unavailable')
                timestamps = list(range(len(series)))
                closes = [float(x) for x in series]
                if tf.get('derive_from_daily'):
                    timestamps, closes = (
                        aggregate_calendar_weeks(timestamps, closes)
                        if period_name == 'weekly' else aggregate_calendar_months(timestamps, closes, 1)
                    )
            else:
                if tf.get('derive_from_daily'):
                    daily_tf = period_cfg['daily']
                    timestamps, closes = cached_source(
                        str(daily_tf['interval']), str(daily_tf['range']), int(daily_tf['min_bars'])
                    )
                    timestamps, closes = (
                        aggregate_calendar_weeks(timestamps, closes)
                        if period_name == 'weekly' else aggregate_calendar_months(timestamps, closes, 1)
                    )
                else:
                    resample_hours = tf.get('resample_hours')
                    if resample_hours is not None:
                        source_interval = str(tf.get('source_interval') or '1h')
                        source_range = str(tf.get('source_range') or tf['range'])
                        source_min_bars = int(tf.get('source_min_bars') or int(tf['min_bars']) * int(resample_hours))
                        timestamps, closes = cached_source(source_interval, source_range, source_min_bars)
                        timestamps, closes = aggregate_intraday_hours(timestamps, closes, int(resample_hours))
                    else:
                        interval = str(tf.get('interval') or tf.get('source_interval'))
                        timestamps, closes = cached_source(interval, str(tf['range']), int(tf['min_bars']))
                        aggregate_months = tf.get('aggregate_calendar_months')
                        if aggregate_months is not None:
                            timestamps, closes = aggregate_calendar_months(timestamps, closes, int(aggregate_months))
            if len(closes) < int(tf['min_bars']):
                raise ValueError(f'insufficient transformed bars: {len(closes)}')
            values = butterfly.rsi_wilder_series(closes, int(rsi_cfg['period']))
            current = next((value for value in reversed(values) if value is not None), None)
            if current is None:
                raise ValueError('RSI unavailable')
            label = condition(float(current), float(rsi_cfg['target']), float(rsi_cfg['near_above_points']), float(rsi_cfg['slightly_below_points']))
            if label is None:
                continue
            prior = next((value for value in reversed(values[:-1]) if value is not None), None)
            rows.append({
                'symbol': symbol, 'name': name, 'categories': categories, 'period': period_name,
                'timeframe': tf['label'], 'rsi': round(float(current), 2),
                'rsi_change': round(float(current) - float(prior), 2) if prior is not None else None,
                'distance': round(abs(float(current) - float(rsi_cfg['target'])), 2),
                'condition': label, 'price': round(float(closes[-1]), 2),
                'return_5_bars_pct': round(pct_change(closes[-6], closes[-1]), 2) if len(closes) >= 6 else None,
                'bar_timestamp_utc': datetime.fromtimestamp(timestamps[-1], timezone.utc).strftime('%Y-%m-%d %H:%M UTC') if timestamps else None,
                'ma_200': ma_200,
            })
        except Exception as exc:
            errors.append(f'{period_name}: {type(exc).__name__}: {exc}'[:220])
    return {'symbol': symbol, 'rows': rows, 'errors': errors}


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else 'n/a'))




def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--periods', required=True, help='Comma-separated: daily,weekly,monthly,quarterly,yearly')
    parser.add_argument('--as-of', default=None, help='ET label supplied by scheduler')
    parser.add_argument('--research-context', default=None, help='Snapshot-specific methodology/status disclosure')
    parser.add_argument('--output', default=None)
    parser.add_argument('--symbols', default=None, help='Comma-separated test/research subset; default full Butterfly universe')
    parser.add_argument('--fixture', default=None, help='JSON fixture: {SYMBOL: {period: [closes...]}}; no network')
    args = parser.parse_args()
    base_cfg, settings = read_json(CONFIG_PATH), read_json(TREASURE_CONFIG_PATH)
    periods = [value.strip().lower() for value in args.periods.split(',') if value.strip()]
    allowed = set(settings['period_timeframes'])
    invalid = sorted(set(periods) - allowed)
    if not periods or invalid:
        raise SystemExit(f'Invalid periods: {invalid or "none"}; allowed: {sorted(allowed)}')
    names, categories = category_universe(base_cfg)
    if args.symbols:
        wanted = {item.strip().upper() for item in args.symbols.split(',') if item.strip()}
        names = {symbol: name for symbol, name in names.items() if symbol in wanted}
    if settings.get('exclude_real_estate', True):
        names = {symbol: name for symbol, name in names.items() if not is_real_estate(symbol, name, categories.get(symbol, []))}
    fixture = read_json(Path(args.fixture)) if args.fixture else None
    symbols = sorted(names)
    results: List[Dict[str, Any]] = []
    batch_size = max(1, int(settings.get('batch_size', len(symbols) or 1)))
    cooldown_seconds = max(0.0, float(settings.get('batch_cooldown_seconds', 0.0)))
    for batch_start in range(0, len(symbols), batch_size):
        batch = symbols[batch_start:batch_start + batch_size]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(max(1, int(settings['max_workers'])), len(batch))) as pool:
            tasks = [pool.submit(snapshot_symbol, symbol, names[symbol], categories.get(symbol, []), periods, settings, fixture) for symbol in batch]
            for task in concurrent.futures.as_completed(tasks):
                results.append(task.result())
        if cooldown_seconds and batch_start + batch_size < len(symbols):
            time.sleep(cooldown_seconds)
    rows = [row for result in results for row in result['rows']]
    errors = {result['symbol']: result['errors'] for result in results if result['errors']}
    local_now = butterfly.local_market_time('US', datetime.now(timezone.utc))
    as_of_et = args.as_of or local_now.strftime('%Y-%m-%d %H:%M %Z')
    earnings = upcoming_earnings(
        (row['symbol'] for row in rows),
        snapshot_date(args.as_of, local_now),
        timeout=float(settings['request_timeout_seconds']),
    )
    for row in rows:
        row.update(earnings.get(row['symbol'], {}))
    market_pulse = fetch_market_pulse(settings)
    payload = {
        'as_of_et': as_of_et,
        'research_context': args.research_context,
        'generated_at_utc': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
        'periods': periods,
        'settings': settings,
        'symbols_scanned': len(symbols),
        'rows': rows,
        'errors': errors,
        'market_pulse': market_pulse,
    }
    output = Path(args.output) if args.output else BASE.parent / 'index.html'
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + '.tmp')
    temporary.write_text(render_dashboard(payload), encoding='utf-8')
    temporary.replace(output)
    print(json.dumps({'html': str(output), 'findings': len(rows), 'symbols_scanned': len(symbols), 'symbols_with_data_errors': len(errors), 'periods': periods}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
