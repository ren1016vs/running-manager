#!/usr/bin/env python3
"""Sync running training menu between Google Calendar and plan/schedule_2027.json."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.json"
PLAN_PATH = ROOT_DIR / "plan" / "schedule_2027.json"

ALLOWED_PREFIXES = ("【ラン】", "【本番】")
WEEKDAYS_JA = ["月", "火", "水", "木", "金", "土", "日"]


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def run_cmd(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\nstderr: {proc.stderr}")
    return proc.stdout


def sanitize_text(text: str, athlete_name: str) -> str:
    for real_name in ("坂口廉", "坂口 廉", "坂口"):
        text = text.replace(real_name, athlete_name)
    return text


def classify_category(title: str, desc: str) -> str:
    if title.startswith("【本番】"):
        return "本番"
    if "ノルウェー" in title:
        return "ノルウェー式"
    if "閾値" in title or "ペース確認" in title or "刺激" in title:
        return "閾値・ペース"
    if "ロング" in title:
        return "ロング走"
    if "リカバリー" in title or "超軽め" in title:
        return "リカバリー"
    if "Zone 2" in title or "ジョグ" in title:
        return "Zone 2"
    return "トレーニング"


def extract_week_label(desc: str) -> str:
    m = re.match(r"^\s*【([^】]+)】", desc)
    return m.group(1) if m else ""


def parse_event_times(ev: dict[str, Any]) -> tuple[str, str, str, str, str]:
    start_obj = ev.get("start") or {}
    end_obj = ev.get("end") or {}
    start_raw = start_obj.get("dateTime") or start_obj.get("date") or ""
    end_raw = end_obj.get("dateTime") or end_obj.get("date") or ""

    date_iso = start_raw[:10]
    weekday = ""
    if date_iso:
        weekday = WEEKDAYS_JA[dt.date.fromisoformat(date_iso).weekday()]

    if "T" in start_raw and "T" in end_raw:
        time_label = f"{start_raw[11:16]}–{end_raw[11:16]}"
    elif "T" in start_raw:
        time_label = start_raw[11:16]
    else:
        time_label = "終日"
    return date_iso, weekday, start_raw, end_raw, time_label


def pull_from_calendar(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    raw = run_cmd([
        "gcalendar",
        "readonly",
        "events",
        "--start",
        "2026-12-06T00:00:00+09:00",
        "--end",
        "2027-03-15T23:59:59+09:00",
        "--max",
        "100",
        "--json",
    ])
    events = json.loads(raw)
    if not isinstance(events, list):
        raise RuntimeError("gcalendar readonly events の出力が配列ではありません。")

    athlete = cfg.get("athlete_name", "REN")
    items: list[dict[str, Any]] = []
    for ev in events:
        summary = (ev.get("summary") or "").strip()
        if not summary.startswith(ALLOWED_PREFIXES):
            continue

        date_iso, weekday, start_raw, end_raw, time_label = parse_event_times(ev)
        desc = sanitize_text((ev.get("description") or "").strip(), athlete)
        title = sanitize_text(summary, athlete)

        items.append({
            "event_id": ev.get("id", ""),
            "date": date_iso,
            "weekday": weekday,
            "start": start_raw,
            "end": end_raw,
            "time_label": time_label,
            "title": title,
            "week_label": extract_week_label(desc),
            "category": classify_category(title, desc),
            "description": desc,
        })

    items.sort(key=lambda x: (x["start"], x["title"]))
    PLAN_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": "google_calendar_primary",
        "race_name": cfg["race_name"],
        "race_date": cfg["race_date"],
        "synced_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec="seconds"),
        "count": len(items),
        "events": items,
    }
    PLAN_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Pulled {len(items)} running events -> {PLAN_PATH}")
    return items


def push_to_calendar(dry_run: bool = False) -> None:
    if not PLAN_PATH.exists():
        raise FileNotFoundError(f"{PLAN_PATH} が見つかりません。先に --pull を実行してください。")
    data = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
    events = data.get("events", [])

    if os.environ.get("GITHUB_ACTIONS") == "true" and not os.environ.get("GOOGLE_CALENDAR_CREDENTIALS"):
        print("GOOGLE_CALENDAR_CREDENTIALS 未設定のため GitHub Actions 上のカレンダー反映をスキップします。")
        return

    updated = 0
    for ev in events:
        event_id = ev.get("event_id")
        if not event_id:
            continue
        if dry_run:
            print(f"[DRY-RUN] would sync {ev['date']} {ev['title']} ({event_id})")
            updated += 1
            continue
        run_cmd([
            "gcalendar",
            "mutate",
            "update",
            event_id,
            "--summary",
            ev["title"],
            "--description",
            ev["description"],
        ])
        updated += 1
    print(f"Push completed: {updated} events checked/updated (dry_run={dry_run}).")


def main() -> None:
    parser = argparse.ArgumentParser(description="Google Calendar ランニング予定同期")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--pull", action="store_true", help="Google Calendar から 【ラン】【本番】 を取得して plan/schedule_2027.json を更新")
    group.add_argument("--push", action="store_true", help="plan/schedule_2027.json の変更を Google Calendar へ差分同期")
    parser.add_argument("--dry-run", action="store_true", help="--push 時に実際には書き換えず確認のみ行う")
    args = parser.parse_args()

    cfg = load_config()
    if args.pull:
        pull_from_calendar(cfg)
    elif args.push:
        push_to_calendar(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
