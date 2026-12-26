#!/usr/bin/env python3
"""Regenerate the RSI snapshot, Leadership and Signal Leads.

Each lane keeps its last good output on failure (see history.py for the
compressed scan history in data/).
"""
from __future__ import annotations
import argparse, json, re, subprocess, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"

def trading_day(day, holidays):
    return day.weekday() < 5 and day.isoformat() not in holidays

def periods_for(now_et, holidays):
    periods = ["1h", "4h", "daily", "weekly", "monthly"]
    nxt = now_et.date() + timedelta(days=1)
    while not trading_day(nxt, holidays):
        nxt += timedelta(days=1)
    if now_et.hour >= 15 and nxt.month != now_et.month:
        if now_et.month in (3, 6, 9, 12):
            periods.append("quarterly")
        if now_et.month == 12:
            periods.append("yearly")
    return periods

def context_for(now_et):
    mins = now_et.hour * 60 + now_et.minute
    if mins < 9 * 60 + 30:
        return "Pre-open research snapshot. Values reflect the latest completed regular session."
    if mins < 16 * 60:
        return "Intraday research snapshot. The 4-hour reading is provisional until its bar completes."
    return "Post-close research snapshot from the completed regular session."

def normalised(html):
    html = re.sub(r"Butterfly Treasure Hunt — [^<]+", "Butterfly Treasure Hunt", html)
    html = re.sub(r"<span>\d{4}-\d{2}-\d{2} [^<]+</span>", "<span>DATE</span>", html, count=1)
    html = re.sub(r"Last updated: [^<]+", "Last updated: DATE", html)
    return html

def refresh_snapshot(args) -> int:
    cfg = json.loads((SCRIPTS / "config.json").read_text())
    holidays = set((cfg.get("market_holidays") or {}).get("US") or [])
    now_et = datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York"))
    if not args.force and not trading_day(now_et.date(), holidays):
        print(f"Not a US trading day ({now_et.date()}); keeping last snapshot.")
        return 0
    periods = periods_for(now_et, holidays)
    tmp = ROOT / ".index.tmp.html"
    cmd = [sys.executable, str(SCRIPTS / "generate.py"), "--periods", ",".join(periods),
           "--output", str(tmp), "--research-context", context_for(now_et)]
    try:
        run = subprocess.run(cmd, text=True, capture_output=True, timeout=1500)
    except Exception as exc:
        print(f"::warning::Refresh failed ({exc}); keeping last good snapshot.")
        tmp.unlink(missing_ok=True)
        return 0
    if run.returncode != 0 or not tmp.exists():
        print(f"::warning::Refresh failed; keeping last good snapshot.\n{run.stdout}\n{run.stderr}")
        tmp.unlink(missing_ok=True)
        return 0
    print(run.stdout.strip())
    html = tmp.read_text(encoding="utf-8")
    match = re.search(r"<strong>(\d+)/(\d+)</strong>", html)
    ok = len(html) > 50000 and "Butterfly Treasure Hunt" in html and match \
        and int(match.group(2)) >= 400 and int(match.group(1)) / int(match.group(2)) >= 0.80
    if not ok:
        print(f"::warning::Refresh coverage check failed ({match.groups() if match else 'no coverage'}); keeping last good snapshot.")
        tmp.unlink(missing_ok=True)
        return 0
    current = ROOT / "index.html"
    if current.exists() and normalised(current.read_text(encoding="utf-8")) == normalised(html):
        print("Snapshot unchanged apart from timestamp; no update.")
        tmp.unlink(missing_ok=True)
        return 0
    tmp.replace(current)
    sw = ROOT / "service-worker.js"
    stamp = now_et.strftime("%Y%m%d%H%M")
    sw.write_text(re.sub(r"butterfly-([\d.]+)-[0-9A-Za-z]+", rf"butterfly-\1-{stamp}", sw.read_text()))
    print(f"Updated index.html ({','.join(periods)}), coverage {match.group(1)}/{match.group(2)}.")
    return 0

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="Run RSI snapshot on weekends/holidays too")
    args = ap.parse_args()
    refresh_snapshot(args)
    # History lane self-gates: scans only on US trading days, otherwise it
    # re-renders from the checkpoint and catches up completed periods.
    run = subprocess.run([sys.executable, str(SCRIPTS / "history.py")],
                         text=True, capture_output=True, timeout=1500)
    print((run.stdout or "").strip())
    if run.returncode != 0:
        print(f"::warning::History refresh failed; keeping last good pages.\n{run.stderr}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
