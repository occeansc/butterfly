#!/usr/bin/env python3
"""Monthly Top 50 liquidity basket maintenance."""
from __future__ import annotations

import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
BASKET = BASE / "basket.json"
NASDAQ_URL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=10000&offset=0&download=true"
METHOD = ("Top 50 US common-stock-like Nasdaq screener rows by latest reported dollar volume, "
          "market cap >= $5B, with monthly hysteresis: retain incumbents through rank 65; "
          "prefer new entrants ranked <= 45; fill remaining slots by rank.")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com/",
}
EXCLUDE = re.compile(r"\b(preferred|warrant|unit|rights|depositary|notes?|debenture|bond)\b", re.I)


def num(value):
    try:
        return float(str(value).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def clean(rows):
    out, seen = [], set()
    for r in rows:
        symbol = str(r.get("symbol") or "").strip().upper().replace(".", "-").replace("/", "-")
        name = str(r.get("name") or "").strip()
        price, volume, cap = num(r.get("lastsale")), num(r.get("volume")), num(r.get("marketCap"))
        if (not symbol or symbol in seen or "^" in symbol or "/" in symbol
                or r.get("country") != "United States" or cap < 5e9
                or price <= 0 or volume <= 0 or EXCLUDE.search(name)
                or "common" not in name.lower()):
            continue
        seen.add(symbol)
        out.append({
            "country": "United States", "dollar_volume": round(price * volume, 2),
            "industry": r.get("industry") or "", "lastsale": price,
            "market_cap": cap, "name": name, "sector": r.get("sector") or "",
            "symbol": symbol, "volume": int(volume),
        })
    out.sort(key=lambda r: -r["dollar_volume"])
    for i, r in enumerate(out, 1):
        r["liquidity_rank"] = i
    return out


def fetch_nasdaq():
    req = urllib.request.Request(NASDAQ_URL, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        rows = json.load(resp)["data"]["rows"]
    if len(rows) < 1000:
        raise ValueError(f"Nasdaq returned only {len(rows)} rows")
    return clean(rows), NASDAQ_URL


def fetch_tradingview():
    cols = ["name", "description", "close", "volume", "market_cap_basic", "sector", "industry", "country"]
    body = {
        "filter": [
            {"left": "market_cap_basic", "operation": "greater", "right": 5e9},
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "subtype", "operation": "equal", "right": "common"},
            {"left": "country", "operation": "equal", "right": "United States"},
        ],
        "markets": ["america"], "columns": cols, "range": [0, 3000],
    }
    req = urllib.request.Request(
        "https://scanner.tradingview.com/america/scan",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": HEADERS["User-Agent"]},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)["data"]
    rows = [{
        "symbol": d[0], "name": f"{d[1]} Common Stock", "lastsale": d[2], "volume": d[3],
        "marketCap": d[4], "sector": d[5], "industry": d[6], "country": d[7],
    } for d in (x["d"] for x in data)]
    if len(rows) < 500:
        raise ValueError(f"TradingView returned only {len(rows)} rows")
    return clean(rows), "https://scanner.tradingview.com/america/scan (Nasdaq screener fallback)"


def select(ranked, incumbents):
    old = set(incumbents)
    chosen = [r for r in ranked if r["symbol"] in old and r["liquidity_rank"] <= 65]
    for r in ranked:
        if len(chosen) >= 50:
            break
        if r not in chosen and r["liquidity_rank"] <= 45:
            chosen.append(r)
    for r in ranked:
        if len(chosen) >= 50:
            break
        if r not in chosen:
            chosen.append(r)
    return sorted(chosen, key=lambda r: r["liquidity_rank"])


def main():
    old = json.loads(BASKET.read_text())
    incumbents = old.get("symbols") or []
    if len(incumbents) != 50 or len(set(incumbents)) != 50:
        print("Existing basket invalid; keeping it.", file=sys.stderr)
        return 1
    try:
        ranked, source = fetch_nasdaq()
    except Exception as exc:
        print(f"Nasdaq unavailable ({exc}); trying fallback.", file=sys.stderr)
        try:
            ranked, source = fetch_tradingview()
        except Exception as exc2:
            print(f"Fallback failed ({exc2}); keeping existing basket.", file=sys.stderr)
            return 1
    if len(ranked) < 100:
        print(f"Only {len(ranked)} eligible rows; keeping existing basket.", file=sys.stderr)
        return 1
    chosen = select(ranked, incumbents)
    symbols = [r["symbol"] for r in chosen]
    if len(symbols) != 50 or len(set(symbols)) != 50:
        print("Selection invalid; keeping existing basket.", file=sys.stderr)
        return 1
    # Sanity: a healthy basket is anchored by the most liquid names.
    if ranked[0]["symbol"] not in symbols or sum(s in incumbents for s in symbols) < 25:
        print("Selection failed sanity check; keeping existing basket.", file=sys.stderr)
        return 1
    rows = [{k: r[k] for k in sorted(r)} for r in chosen]
    payload = {
        "count": 50,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "method": METHOD, "rows": rows, "source": source, "symbols": symbols,
    }
    tmp = BASKET.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n")
    tmp.replace(BASKET)
    added = [s for s in symbols if s not in incumbents]
    removed = [s for s in incumbents if s not in symbols]
    print(f"Top 50: 50 -> 50 | retained {50 - len(added)} | added {len(added)} | removed {len(removed)}")
    print(f"Added: {', '.join(added) or 'none'}")
    print(f"Removed: {', '.join(removed) or 'none'}")
    print(f"Source: {source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
