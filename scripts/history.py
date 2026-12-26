#!/usr/bin/env python3
"""Sustainable Leadership + Signal Leads refresh from compressed history.

Stores live in data/ as deterministic gzip (audit observations, monitor
checkpoint, scan journal) and are excluded from the deployed site. Each run
works in a temp directory and only writes back after validation, so a failed
scan or render keeps the last good pages and stores.

- Trading days: run the monitor scan (appends audit observations in the exact
  production schema, updates the checkpoint, renders Signal Leads).
- Non-trading days: no scan (avoids duplicate observations); pages are
  re-rendered from the checkpoint and any completed period is caught up.
- Leadership: completed periods only. Weekly/monthly regenerate on the last
  trading day of the period after the close, or on the next refresh if that
  slot was missed (the audit window excludes later scans).
- Every completed scan appends one journal line going forward. The imported
  history has no complete past scan journal and no age-based lead expiry.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
DATA = ROOT / "data"
ET = ZoneInfo("America/New_York")
STORES = {"audit.jsonl": "audit.jsonl.gz", "state.json": "state.json.gz",
          "journal.jsonl": "journal.jsonl.gz"}


def gunzip(src: Path, dst: Path) -> None:
    with gzip.open(src, "rb") as fh, open(dst, "wb") as out:
        shutil.copyfileobj(fh, out, 1024 * 1024)


def gzip_deterministic(src: Path, dst: Path) -> None:
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    with open(src, "rb") as fh, open(tmp, "wb") as out:
        with gzip.GzipFile(filename="", mode="wb", fileobj=out,
                           compresslevel=6, mtime=0) as gz:
            shutil.copyfileobj(fh, gz, 1024 * 1024)
    tmp.replace(dst)


def trading_day(day: date, holidays: set) -> bool:
    return day.weekday() < 5 and day.isoformat() not in holidays


def last_trading_day_on_or_before(day: date, holidays: set) -> date:
    while not trading_day(day, holidays):
        day -= timedelta(days=1)
    return day


def latest_completed(period: str, today: date, post_close: bool, holidays: set) -> date:
    """End date (last trading day) of the latest completed week/month."""
    if period == "weekly":
        # Sunday of the current week; the week completes on its last trading day.
        sunday = today + timedelta(days=6 - today.weekday())
        end = last_trading_day_on_or_before(sunday, holidays)
        if end > today or (end == today and not post_close):
            end = last_trading_day_on_or_before(sunday - timedelta(days=7), holidays)
        return end
    first_next = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    end = last_trading_day_on_or_before(first_next - timedelta(days=1), holidays)
    if end > today or (end == today and not post_close):
        end = last_trading_day_on_or_before(today.replace(day=1) - timedelta(days=1), holidays)
    return end


def published_end(period: str):
    try:
        manifest = json.loads((ROOT / "leadership" / "manifest.json").read_text())
        for report in manifest.get("reports", []):
            if report.get("period") == period:
                dates = re.findall(r"\d{4}-\d{2}-\d{2}", str(report.get("coverage", "")))
                return date.fromisoformat(dates[-1]) if dates else None
    except Exception:
        return None
    return None


def run(cmd, env, timeout=1500):
    done = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout, env=env)
    if done.returncode != 0:
        raise RuntimeError(f"{Path(cmd[1]).name} failed: {(done.stderr or done.stdout)[-800:]}")
    return done.stdout.strip()


def main() -> int:
    cfg = json.loads((SCRIPTS / "monitor-config.json").read_text())
    holidays = set((cfg.get("market_holidays") or {}).get("US") or [])
    half_days = {str(d.get("date")): str(d.get("close", "13:00"))
                 for d in (cfg.get("market_half_days") or {}).get("US") or []}
    now_et = datetime.now(timezone.utc).astimezone(ET)
    today = now_et.date()
    close = half_days.get(today.isoformat(), "16:00")
    post_close = now_et.strftime("%H:%M") >= close
    scan_due = trading_day(today, holidays)

    with tempfile.TemporaryDirectory(prefix="butterfly-history-") as tmp_name:
        work = Path(tmp_name)
        for plain, packed in STORES.items():
            gunzip(DATA / packed, work / plain)
        env = os.environ | {
            "PYTHONDONTWRITEBYTECODE": "1",
            "BUTTERFLY_STATE_PATH": str(work / "state.json"),
            "BUTTERFLY_AUDIT_PATH": str(work / "audit.jsonl"),
            "BUTTERFLY_REPORTS_DIR": str(work / "reports"),
            "BUTTERFLY_LEADERSHIP_OUTPUT": str(work / "leadership"),
            "BUTTERFLY_LEADS_OUTPUT": str(work / "leads" / "index.html"),
        }
        scanned = False
        if scan_due:
            env["BUTTERFLY_FORCE_MARKET_OPEN"] = "1"
            out = run([sys.executable, str(SCRIPTS / "monitor.py")], env)
            scanned = True
            print(out[-500:] if out else "Monitor scan completed.")
        state = json.loads((work / "state.json").read_text())
        summary = state.get("last_run_summary") or {}
        if scanned:
            if state.get("last_run_utc") != summary.get("run_utc"):
                raise RuntimeError("scan summary does not match checkpoint timestamp")
            if int(summary.get("scanned_symbols") or 0) < 400:
                raise RuntimeError(f"scan coverage too low: {summary.get('scanned_symbols')}")
            if int(summary.get("passed_symbols") or 0) < 400:
                raise RuntimeError(f"scan pass coverage too low: {summary.get('passed_symbols')}")
            audit = summary.get("opportunity_audit") or {}
            entry = {
                "type": "scan", "run_utc": summary.get("run_utc"),
                "scanned_symbols": summary.get("scanned_symbols"),
                "universe_symbols": summary.get("universe_symbols"),
                "errors_count": summary.get("errors_count"),
                "eligible_observations": audit.get("eligible"),
                "audit_rows_written": audit.get("written"),
                "leads": len(summary.get("top_six") or []),
                "lead_symbols": [r.get("symbol") for r in summary.get("top_six") or []],
            }
            with open(work / "journal.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, sort_keys=True) + "\n")

        # Seed period reports from the published pages so a period that is not
        # due keeps its last completed report; due periods overwrite with newer.
        reports = work / "reports"
        reports.mkdir()
        for period in ("weekly", "monthly"):
            end = published_end(period)
            source = ROOT / "leadership" / f"{period}-report.html"
            if end and source.exists():
                start = (end - timedelta(days=end.weekday())) if period == "weekly" \
                    else end.replace(day=1)
                shutil.copyfile(source, reports /
                                f"Butterfly_{period.title()}_Leadership_{start}_to_{end}.html")
        generated = {}
        for period in ("weekly", "monthly"):
            end = latest_completed(period, today, post_close, holidays)
            published = published_end(period)
            if published is None or end > published:
                run([sys.executable, str(SCRIPTS / "leadership.py"), "--period", period,
                     "--as-of", end.isoformat(), "--quiet"], env, timeout=600)
                generated[period] = end.isoformat()
        run([sys.executable, str(SCRIPTS / "leadership_renderer.py")], env, timeout=300)
        if not scanned:
            # Monitor renders leads after a scan; otherwise render from checkpoint.
            run([sys.executable, str(SCRIPTS / "leads_renderer.py"),
                 "--state", str(work / "state.json"),
                 "--output", str(work / "leads" / "index.html")], env, timeout=300)

        # Validate before anything is written back.
        counts = {}
        for period, cap in (("weekly", 30), ("monthly", 120)):
            data = json.loads((work / "leadership" / f"{period}.json").read_text())
            counts[period] = len(data.get("rows") or [])
            if not data.get("available") or counts[period] == 0 or counts[period] > cap:
                raise RuntimeError(f"{period} leadership validation failed: {counts[period]}")
        leads_html = (work / "leads" / "index.html").read_text(encoding="utf-8")
        cards = leads_html.count('<article class="lead-card">')
        expected = len(summary.get("top_six") or []) or min(3, cards)
        if str(summary.get("run_utc")) not in leads_html or cards < expected:
            raise RuntimeError(f"leads validation failed: {cards} cards, expected {expected}")

        # Write back pages, then stores, only where content changed.
        changed = []
        for src_dir, dst_dir in ((work / "leadership", ROOT / "leadership"),
                                 (work / "leads", ROOT / "leads")):
            dst_dir.mkdir(exist_ok=True)
            for src in sorted(src_dir.iterdir()):
                dst = dst_dir / src.name
                if not dst.exists() or dst.read_bytes() != src.read_bytes():
                    shutil.copyfile(src, dst)
                    changed.append(str(dst.relative_to(ROOT)))
        for plain, packed in STORES.items():
            packed_tmp = work / packed
            gzip_deterministic(work / plain, packed_tmp)
            if packed_tmp.read_bytes() != (DATA / packed).read_bytes():
                shutil.copyfile(packed_tmp, DATA / packed)
                changed.append(f"data/{packed}")
        if changed:
            sw = ROOT / "service-worker.js"
            stamp = now_et.strftime("%Y%m%d%H%M")
            text = re.sub(r"butterfly-([\d.]+)-[0-9A-Za-z]+",
                          rf"butterfly-\1-{stamp}", sw.read_text())
            if text != sw.read_text():
                sw.write_text(text)
                changed.append("service-worker.js")
        print(json.dumps({"scan": scanned, "generated": generated, "counts": counts,
                          "lead_cards": cards, "changed": changed}))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"::warning::History refresh failed ({exc}); keeping last good pages and stores.")
        raise SystemExit(0)
