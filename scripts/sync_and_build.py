#!/usr/bin/env python3
"""Sync Muse Apple Health summary from Google Drive and build macOS-style dark dashboards."""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import analyze_gpx  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.json"
DATA_DIR = ROOT_DIR / "data"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
LATEST_MD_PATH = DATA_DIR / "latest.md"
HISTORY_JSON_PATH = DATA_DIR / "history.json"
DOCS_DIR = ROOT_DIR / "docs"
PLANS_DIR = ROOT_DIR / "plans"
DASHBOARD_HTML_PATH = DOCS_DIR / "index.html"
LATEST_REPORT_PATH = DOCS_DIR / "latest.md"
ROADMAP_MD_PATH = PLANS_DIR / "roadmap.md"
PLAN_JSON_PATH = ROOT_DIR / "plan" / "schedule_2027.json"


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_schedule() -> list[dict[str, Any]]:
    if not PLAN_JSON_PATH.exists():
        return []
    with PLAN_JSON_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("events", [])


def run_cmd(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\nstderr: {proc.stderr}")
    return proc.stdout


def download_latest_from_drive(cfg: dict[str, Any]) -> dict[str, Any]:
    """Find the newest matching file in Gemini_Inbox by modifiedTime and download it."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)

    raw = run_cmd([
        "gdrive",
        "readonly",
        "search",
        "--parent-id",
        cfg["drive_folder_id"],
        "--name-contains",
        cfg["source_name_query"],
        "--json",
    ])
    items = json.loads(raw)
    if not isinstance(items, list) or not items:
        raise RuntimeError("Google Drive で対象ファイルが見つかりませんでした。")

    items.sort(key=lambda x: x.get("modifiedTime", ""), reverse=True)
    latest = items[0]
    file_id = latest["id"]

    run_cmd(["gdrive", "readonly", "download", file_id, "--out", str(LATEST_MD_PATH)])
    return latest


def infer_year(month: int, day: int, ref_date: dt.date) -> int:
    """Infer year for MM/DD based on reference update date (handles Dec -> Jan)."""
    if ref_date.month <= 4 and month >= 10:
        return ref_date.year - 1
    if ref_date.month >= 10 and month <= 4:
        return ref_date.year + 1
    return ref_date.year


def parse_float(text: str) -> float | None:
    m = re.search(r"[-+]?\d+(?:\.\d+)?", text.replace(",", ""))
    return float(m.group(0)) if m else None


def parse_int(text: str) -> int | None:
    m = re.search(r"\d+", text.replace(",", ""))
    return int(m.group(0)) if m else None


def sanitize_public_text(text: str, athlete_name: str) -> str:
    """Remove real name occurrences from strings before exporting to docs/ or plans/."""
    for real_name in ("坂口廉", "坂口 廉", "坂口"):
        text = text.replace(real_name, athlete_name)
    return text


def format_pace(pace_min: float) -> str:
    minutes = int(pace_min)
    seconds = round((pace_min - minutes) * 60)
    if seconds == 60:
        minutes += 1
        seconds = 0
    return f"{minutes}:{seconds:02d}"


def format_pace_prime(pace_min: float) -> str:
    minutes = int(pace_min)
    seconds = round((pace_min - minutes) * 60)
    if seconds == 60:
        minutes += 1
        seconds = 0
    return f"{minutes}'{seconds:02d}\""


def format_duration(sec: int) -> str:
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def parse_muse_markdown(md_text: str, athlete_name: str) -> dict[str, Any]:
    lines = [line.strip() for line in md_text.splitlines()]

    updated_at = dt.date.today().isoformat()
    for line in lines:
        m = re.match(r"^最終更新[:：]\s*(\d{4})年(\d{1,2})月(\d{1,2})日", line)
        if m:
            updated_at = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
            break
    ref_date = dt.date.fromisoformat(updated_at)

    summary: dict[str, Any] = {
        "updated_at": updated_at,
        "vo2max": None,
        "vo2max_date": None,
        "rhr_note": "",
        "hrv_note": "",
    }
    daily_map: dict[str, dict[str, Any]] = {}
    workouts: list[dict[str, Any]] = []

    section = ""
    for line in lines:
        if not line:
            continue
        if line.startswith("■"):
            section = line
            continue

        if "現在の指標" in section and line.startswith("・"):
            if "VO2max" in line:
                m = re.search(r"VO2max[:：]\s*([0-9.]+)", line)
                if m:
                    summary["vo2max"] = float(m.group(1))
                dm = re.search(r"(\d{4}-\d{2}-\d{2})", line)
                if dm:
                    summary["vo2max_date"] = dm.group(1)
            elif "安静時心拍" in line:
                summary["rhr_note"] = sanitize_public_text(line.lstrip("・"), athlete_name)
            elif "HRV" in line:
                summary["hrv_note"] = sanitize_public_text(line.lstrip("・"), athlete_name)

        elif "日次データ" in section:
            m = re.match(r"^(\d{1,2})/(\d{1,2})[:：]\s*(.+)$", line)
            if not m:
                continue
            month, day = int(m.group(1)), int(m.group(2))
            date_iso = dt.date(infer_year(month, day, ref_date), month, day).isoformat()
            parts = [p.strip() for p in m.group(3).split("／")]
            if len(parts) < 4:
                continue
            entry = daily_map.setdefault(date_iso, {"date": date_iso})
            entry["rhr"] = None if "記録なし" in parts[0] else parse_float(parts[0])
            entry["hrv"] = None if "記録なし" in parts[1] else parse_float(parts[1])
            entry["steps"] = None if "記録なし" in parts[2] else parse_int(parts[2])
            entry["distance_km"] = None if "記録なし" in parts[3] else parse_float(parts[3])

        elif "ランニングのワークアウト記録" in section:
            m = re.match(r"^(\d{1,2})/(\d{1,2})[:：]\s*(.+)$", line)
            if not m:
                continue
            month, day = int(m.group(1)), int(m.group(2))
            date_iso = dt.date(infer_year(month, day, ref_date), month, day).isoformat()
            body = m.group(3)
            note_parts: list[str] = []
            nm = re.search(r"[（(]([^）)]+)[）)]", body)
            if nm:
                note_parts.append(sanitize_public_text(nm.group(1), athlete_name))
            parts = [p.strip() for p in body.split("／")]
            dist_km = parse_float(parts[0]) if len(parts) >= 1 else None
            dur_sec = None
            if len(parts) >= 2:
                dm = re.search(r"(?:(\d+)時間)?(\d+)分(\d+)秒", parts[1])
                if dm:
                    hh = int(dm.group(1) or 0)
                    mm = int(dm.group(2))
                    ss = int(dm.group(3))
                    dur_sec = hh * 3600 + mm * 60 + ss
            avg_hr = None
            max_hr = None
            if len(parts) >= 3:
                hm = re.search(r"平均心拍\s*(\d+)", parts[2])
                if hm:
                    avg_hr = int(hm.group(1))
                mx = re.search(r"最大\s*(\d+)", parts[2])
                if mx:
                    max_hr = int(mx.group(1))
            if dist_km and dur_sec and dist_km > 0:
                pace_min = (dur_sec / 60.0) / dist_km
                workouts.append({
                    "date": date_iso,
                    "distance_km": round(dist_km, 2),
                    "duration_sec": dur_sec,
                    "duration_str": format_duration(dur_sec),
                    "pace_min_per_km": round(pace_min, 2),
                    "pace_str": format_pace(pace_min),
                    "avg_hr": avg_hr,
                    "max_hr": max_hr,
                    "note": " / ".join(note_parts),
                })

        elif "睡眠" in section:
            m = re.match(r"^(\d{1,2})/(\d{1,2})就寝分[:：]\s*(.+)$", line)
            if not m:
                continue
            month, day = int(m.group(1)), int(m.group(2))
            date_iso = dt.date(infer_year(month, day, ref_date), month, day).isoformat()
            body = m.group(3)
            entry = daily_map.setdefault(date_iso, {"date": date_iso})
            hm = re.search(r"約?\s*([0-9.]+)\s*時間", body)
            if hm:
                entry["sleep_hours"] = float(hm.group(1))
            dm = re.search(r"深い\s*([0-9.]+)h", body)
            if dm:
                entry["sleep_deep"] = float(dm.group(1))
            rm = re.search(r"REM\s*([0-9.]+)h", body)
            if rm:
                entry["sleep_rem"] = float(rm.group(1))
            entry["sleep_note"] = sanitize_public_text(body, athlete_name)

    return {
        "summary": summary,
        "daily": daily_map,
        "workouts": workouts,
    }


def merge_history(parsed: dict[str, Any], drive_meta: dict[str, Any]) -> dict[str, Any]:
    if HISTORY_JSON_PATH.exists():
        with HISTORY_JSON_PATH.open("r", encoding="utf-8") as f:
            history = json.load(f)
    else:
        history = {"summary": {}, "daily": {}, "workouts": {}}

    history["summary"] = {
        **history.get("summary", {}),
        **parsed["summary"],
        "drive_file_id": drive_meta.get("id", ""),
        "drive_modified_time": drive_meta.get("modifiedTime", ""),
    }

    daily = history.setdefault("daily", {})
    for date_iso, item in parsed["daily"].items():
        prev = daily.get(date_iso, {"date": date_iso})
        for k, v in item.items():
            if v is not None and v != "":
                prev[k] = v
            elif k not in prev:
                prev[k] = v
        daily[date_iso] = prev

    w_map = history.setdefault("workouts", {})
    for w in parsed["workouts"]:
        key = f"{w['date']}_{w['distance_km']:.2f}_{w['duration_sec']}"
        w_map[key] = w

    with HISTORY_JSON_PATH.open("w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)

    snap_path = SNAPSHOT_DIR / f"{parsed['summary']['updated_at']}.md"
    shutil.copy2(LATEST_MD_PATH, snap_path)
    return history


def build_coaching_advice(
    cfg: dict[str, Any],
    summary: dict[str, Any],
    daily_list: list[dict[str, Any]],
    workouts_list: list[dict[str, Any]],
) -> tuple[list[dict[str, str]], list[str]]:
    """Return weekly menu items and data-driven coaching insights for 5'30\"/km target."""
    latest_w = workouts_list[-1] if workouts_list else None
    sleep_vals = [d["sleep_hours"] for d in daily_list if d.get("sleep_hours") is not None]
    min_sleep = min(sleep_vals) if sleep_vals else None
    target_pace = cfg["target_pace_min_per_km"]
    target_prime = format_pace_prime(target_pace)

    insights: list[str] = []
    if latest_w:
        diff_sec = round((latest_w["pace_min_per_km"] - target_pace) * 60)
        insights.append(
            f"直近ロング走（{latest_w['date'][5:].replace('-', '/')}）は "
            f"{latest_w['distance_km']}km を平均 {latest_w['pace_str']}/km（目標 {target_prime}/km まであと {diff_sec:+d}秒/km）。"
            f"まずは10kmを走り切れたことが大きな前進です。"
        )
        if latest_w.get("avg_hr") and latest_w["avg_hr"] >= 158:
            insights.append(
                f"直近の平均心拍は {latest_w['avg_hr']} bpm（最大 {latest_w.get('max_hr', '-')} bpm）と高め。"
                "平日のジョグは心拍 140〜150 bpm（キロ 6:30〜6:50）に抑えて有酸素の土台を厚くし、ポイント練習で 5'30\"/km に寄せるのが最短です。"
            )
    if summary.get("vo2max"):
        insights.append(
            f"現在の VO2max は {summary['vo2max']}。ハーフ 5'30\"/km（約1:56）の目安（45〜47）に向けて、"
            "12月は有酸素ジョグの継続と距離耐性づくりに集中しましょう。"
        )
    if min_sleep is not None and min_sleep < 6.0:
        insights.append(
            f"直近で睡眠 {min_sleep:.1f} 時間の日がありました。強い練習の翌日は 7 時間以上の睡眠を優先し、回復を最大化しましょう。"
        )

    weekly_menu = [
        {"day": "火", "title": "イージージョグ 40分", "detail": "5〜6km / 目安 6:35〜6:55/km（心拍 140〜150）"},
        {"day": "木", "title": "ビルドアップ 6km", "detail": "前半 6:20/km → ラスト2km 5'30\"/km（余裕残し）"},
        {"day": "土", "title": "LSD・ロング走 10〜12km", "detail": "6:25〜6:45/km で会話できるペースを維持"},
        {"day": "日", "title": "完全休養 or ウォーク30分", "detail": "HRV・睡眠を見て疲労抜き"},
    ]
    return weekly_menu, insights


def svg_distance_pace_chart(workouts: list[dict[str, Any]], target_pace: float) -> str:
    w, h = 640, 260
    pad_l, pad_r, pad_t, pad_b = 46, 54, 28, 44
    cw = w - pad_l - pad_r
    ch = h - pad_t - pad_b
    if not workouts:
        return '<svg viewBox="0 0 640 260"><text x="320" y="130" text-anchor="middle" fill="#98989D">ワークアウトデータがありません</text></svg>'

    data = workouts[-10:]
    n = len(data)
    max_dist = max(max(d["distance_km"] for d in data), 12.0) * 1.15
    paces = [d["pace_min_per_km"] for d in data] + [target_pace]
    min_pace = max(4.5, min(paces) - 0.45)
    max_pace = max(paces) + 0.45

    def y_dist(v: float) -> float:
        return pad_t + ch - (v / max_dist) * ch

    def y_pace(p: float) -> float:
        ratio = (max_pace - p) / max(max_pace - min_pace, 0.1)
        return pad_t + ch - ratio * ch

    parts = [
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="ランニング距離とペース推移">',
        '<defs><linearGradient id="appleBlueBar" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#0A84FF" stop-opacity="0.95"/>'
        '<stop offset="100%" stop-color="#0A84FF" stop-opacity="0.35"/>'
        '</linearGradient></defs>',
    ]

    for frac in (0.25, 0.5, 0.75, 1.0):
        yv = pad_t + ch * (1 - frac)
        val = max_dist * frac
        parts.append(f'<line x1="{pad_l}" y1="{yv:.1f}" x2="{w - pad_r}" y2="{yv:.1f}" stroke="rgba(255,255,255,0.08)" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{yv + 4:.1f}" text-anchor="end" font-size="10" fill="#636366">{val:.0f}km</text>')

    ty = y_pace(target_pace)
    parts.append(
        f'<line x1="{pad_l}" y1="{ty:.1f}" x2="{w - pad_r}" y2="{ty:.1f}" '
        'stroke="#30D158" stroke-width="1.5" stroke-dasharray="4,4"/>'
    )
    parts.append(
        f'<text x="{w - pad_r + 5}" y="{ty + 4:.1f}" font-size="10" font-weight="600" fill="#30D158">目標 {format_pace_prime(target_pace)}</text>'
    )

    step = cw / n
    bar_w = min(32.0, step * 0.50)
    pts: list[tuple[float, float, dict[str, Any]]] = []
    for i, item in enumerate(data):
        cx = pad_l + step * (i + 0.5)
        bx = cx - bar_w / 2
        by = y_dist(item["distance_km"])
        bh = pad_t + ch - by
        parts.append(
            f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="6" fill="url(#appleBlueBar)"/>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{by - 5:.1f}" text-anchor="middle" font-size="10" fill="#64D2FF">{item["distance_km"]:.1f}</text>'
        )
        label = item["date"][5:].replace("-", "/")
        parts.append(
            f'<text x="{cx:.1f}" y="{h - 22}" text-anchor="middle" font-size="10" fill="#98989D">{label}</text>'
        )
        py = y_pace(item["pace_min_per_km"])
        pts.append((cx, py, item))

    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in pts)
    parts.append(f'<polyline fill="none" stroke="#FF9F0A" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" points="{poly}"/>')
    for x, y, item in pts:
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#FF9F0A" stroke="#1C1C1E" stroke-width="1.5"/>')
        parts.append(f'<text x="{x:.1f}" y="{y - 8:.1f}" text-anchor="middle" font-size="10" font-weight="600" fill="#FFD60A">{item["pace_str"]}</text>')

    parts.append(
        f'<g transform="translate(46,12)">'
        '<rect x="0" y="0" width="10" height="10" rx="3" fill="#0A84FF"/>'
        '<text x="14" y="9" font-size="10" fill="#98989D">距離(km)</text>'
        '<circle cx="76" cy="5" r="4" fill="#FF9F0A"/>'
        '<text x="84" y="9" font-size="10" fill="#98989D">平均ペース(/km)</text>'
        '<line x1="170" y1="5" x2="188" y2="5" stroke="#30D158" stroke-width="2" stroke-dasharray="4,3"/>'
        f'<text x="193" y="9" font-size="10" fill="#30D158">目標 {format_pace_prime(target_pace)}</text>'
        '</g>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def svg_hr_chart(workouts: list[dict[str, Any]]) -> str:
    w, h = 640, 230
    pad_l, pad_r, pad_t, pad_b = 46, 20, 28, 38
    cw = w - pad_l - pad_r
    ch = h - pad_t - pad_b
    data = [d for d in workouts[-10:] if d.get("avg_hr")]
    if not data:
        return '<svg viewBox="0 0 640 230"><text x="320" y="115" text-anchor="middle" fill="#98989D">心拍データがありません</text></svg>'

    min_hr, max_hr = 120, 195

    def y_hr(v: float) -> float:
        return pad_t + ch - ((v - min_hr) / (max_hr - min_hr)) * ch

    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="ランニング心拍推移">']
    z_top = y_hr(160)
    z_bot = y_hr(140)
    parts.append(f'<rect x="{pad_l}" y="{z_top:.1f}" width="{cw}" height="{z_bot - z_top:.1f}" rx="4" fill="#30D158" fill-opacity="0.10"/>')
    parts.append(f'<text x="{pad_l + 8}" y="{z_top + 14:.1f}" font-size="10" fill="#30D158">有酸素ベース帯 (140–160 bpm)</text>')

    for tick in (130, 150, 170, 190):
        yv = y_hr(tick)
        parts.append(f'<line x1="{pad_l}" y1="{yv:.1f}" x2="{w - pad_r}" y2="{yv:.1f}" stroke="rgba(255,255,255,0.08)" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{yv + 4:.1f}" text-anchor="end" font-size="10" fill="#636366">{tick}</text>')

    step = cw / len(data)
    avg_pts: list[tuple[float, float, int]] = []
    max_pts: list[tuple[float, float, int]] = []
    for i, item in enumerate(data):
        cx = pad_l + step * (i + 0.5)
        avg_pts.append((cx, y_hr(item["avg_hr"]), item["avg_hr"]))
        if item.get("max_hr"):
            max_pts.append((cx, y_hr(item["max_hr"]), item["max_hr"]))
        label = item["date"][5:].replace("-", "/")
        parts.append(f'<text x="{cx:.1f}" y="{h - 14}" text-anchor="middle" font-size="10" fill="#98989D">{label}</text>')

    if max_pts:
        poly_max = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in max_pts)
        parts.append(f'<polyline fill="none" stroke="#FF375F" stroke-width="2" stroke-dasharray="4,3" points="{poly_max}"/>')
        for x, y, val in max_pts:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="#FF375F"/>')
            parts.append(f'<text x="{x:.1f}" y="{y - 7:.1f}" text-anchor="middle" font-size="9.5" fill="#FF6482">{val}</text>')

    poly_avg = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in avg_pts)
    parts.append(f'<polyline fill="none" stroke="#0A84FF" stroke-width="2.5" points="{poly_avg}"/>')
    for x, y, val in avg_pts:
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#0A84FF" stroke="#1C1C1E" stroke-width="1.5"/>')
        parts.append(f'<text x="{x:.1f}" y="{y + 14:.1f}" text-anchor="middle" font-size="10" font-weight="600" fill="#64D2FF">{val}</text>')

    parts.append(
        '<g transform="translate(46,12)">'
        '<circle cx="5" cy="5" r="4" fill="#0A84FF"/>'
        '<text x="13" y="9" font-size="10" fill="#98989D">平均心拍</text>'
        '<circle cx="76" cy="5" r="4" fill="#FF375F"/>'
        '<text x="84" y="9" font-size="10" fill="#98989D">最大心拍</text>'
        '</g>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def svg_condition_chart(daily_list: list[dict[str, Any]]) -> str:
    w, h = 640, 240
    pad_l, pad_r, pad_t, pad_b = 42, 36, 28, 40
    cw = w - pad_l - pad_r
    ch = h - pad_t - pad_b
    data = daily_list[-14:]
    if not data:
        return '<svg viewBox="0 0 640 240"><text x="320" y="120" text-anchor="middle" fill="#98989D">日次データがありません</text></svg>'

    max_dist = max([d.get("distance_km") or 0 for d in data] + [12.0]) * 1.15
    step = cw / len(data)
    bar_w = min(22.0, step * 0.5)

    def y_dist(v: float) -> float:
        return pad_t + ch - (v / max_dist) * ch

    def y_hrv(v: float) -> float:
        return pad_t + ch - ((v - 25.0) / 50.0) * ch

    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="日次コンディション推移">']
    for frac in (0.25, 0.5, 0.75, 1.0):
        yv = pad_t + ch * (1 - frac)
        parts.append(f'<line x1="{pad_l}" y1="{yv:.1f}" x2="{w - pad_r}" y2="{yv:.1f}" stroke="rgba(255,255,255,0.08)" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{yv + 4:.1f}" text-anchor="end" font-size="9.5" fill="#636366">{max_dist * frac:.0f}km</text>')

    hrv_pts: list[tuple[float, float, float]] = []
    rhr_pts: list[tuple[float, float, float]] = []
    for i, item in enumerate(data):
        cx = pad_l + step * (i + 0.5)
        dist = item.get("distance_km") or 0.0
        if dist > 0:
            by = y_dist(dist)
            parts.append(f'<rect x="{cx - bar_w / 2:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{pad_t + ch - by:.1f}" rx="4" fill="#2C2C2E"/>')
        if item.get("hrv") is not None:
            hrv_pts.append((cx, y_hrv(item["hrv"]), item["hrv"]))
        if item.get("rhr") is not None:
            rhr_pts.append((cx, y_hrv(item["rhr"]), item["rhr"]))
        if i % 2 == 0 or i == len(data) - 1:
            parts.append(f'<text x="{cx:.1f}" y="{h - 16}" text-anchor="middle" font-size="9.5" fill="#98989D">{item["date"][5:].replace("-", "/")}</text>')

    if rhr_pts:
        parts.append(f'<polyline fill="none" stroke="#FF9F0A" stroke-width="2" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _ in rhr_pts)}"/>')
        for x, y, _ in rhr_pts:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="#FF9F0A"/>')

    if hrv_pts:
        parts.append(f'<polyline fill="none" stroke="#BF5AF2" stroke-width="2.5" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _ in hrv_pts)}"/>')
        for x, y, val in hrv_pts:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="#BF5AF2" stroke="#1C1C1E" stroke-width="1"/>')
            parts.append(f'<text x="{x:.1f}" y="{y - 7:.1f}" text-anchor="middle" font-size="9" fill="#DA8FFF">{val:.0f}</text>')

    parts.append(
        '<g transform="translate(44,12)">'
        '<rect x="0" y="0" width="10" height="10" rx="3" fill="#3A3A3C"/>'
        '<text x="14" y="9" font-size="10" fill="#98989D">歩行+ラン距離</text>'
        '<circle cx="96" cy="5" r="4" fill="#BF5AF2"/>'
        '<text x="104" y="9" font-size="10" fill="#98989D">HRV(ms)</text>'
        '<circle cx="164" cy="5" r="4" fill="#FF9F0A"/>'
        '<text x="172" y="9" font-size="10" fill="#98989D">安静時心拍(bpm)</text>'
        '</g>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def render_roadmap_html(today: dt.date, target_prime: str) -> str:
    phases = [
        ("Phase 1", "12月｜土台作り", "週 20–25 km", "有酸素ジョグ + 10km", (dt.date(2026, 12, 1), dt.date(2026, 12, 31))),
        ("Phase 2", "1月｜距離耐性", "週 28–35 km", "15km走・心拍150台", (dt.date(2027, 1, 1), dt.date(2027, 1, 31))),
        ("Phase 3", "2月｜ペース定着", "週 35–45 km", f"{target_prime}閾値・18–20km", (dt.date(2027, 2, 1), dt.date(2027, 2, 28))),
        ("Phase 4", "3月｜調整・本番", "テーパリング", f"3/13 ハーフ {target_prime}", (dt.date(2027, 3, 1), dt.date(2027, 3, 13))),
    ]
    cards: list[str] = []
    for idx, (p_label, title, vol, key_session, date_range) in enumerate(phases):
        active = date_range[0] <= today <= date_range[1]
        active_cls = " is-active" if active else ""
        badge = "NOW" if active else p_label
        arrow = "<div class='rm-arrow' aria-hidden='true'></div>" if idx < len(phases) - 1 else ""
        cards.append(
            f"<div class='rm-step{active_cls}'>"
            f"<div class='rm-card'>"
            f"<span class='rm-badge'>{html.escape(badge)}</span>"
            f"<div class='rm-title'>{html.escape(title)}</div>"
            f"<div class='rm-vol'>{html.escape(vol)}</div>"
            f"<div class='rm-key'>{html.escape(key_session)}</div>"
            f"</div>{arrow}</div>"
        )
    return f"<div class='roadmap-grid'>{''.join(cards)}</div>"


def category_badge_class(category: str) -> str:
    if category == "本番":
        return "cat-race"
    if category in ("ノルウェー式", "閾値・ペース"):
        return "cat-key"
    if category == "ロング走":
        return "cat-long"
    if category == "リカバリー":
        return "cat-rec"
    return "cat-z2"


def render_schedule_cards(events: list[dict[str, Any]]) -> str:
    if not events:
        return "<div class='menu-detail'>カレンダー予定が未同期です。<code>python3 scripts/sync_calendar.py --pull</code> を実行してください。</div>"
    cards: list[str] = []
    for ev in events:
        date_disp = ev["date"][5:].replace("-", "/")
        cat = ev.get("category", "トレーニング")
        cls = category_badge_class(cat)
        title_clean = ev["title"].replace("【ラン】", "").replace("【本番】", "🏁 ").strip()
        desc_lines = [html.escape(line.strip()) for line in (ev.get("description") or "").splitlines() if line.strip()]
        desc_html = "<br>".join(desc_lines)
        cards.append(
            f"<div class='cal-card'>"
            f"<div class='cal-head'>"
            f"<span class='day-badge'>{html.escape(ev.get('weekday', ''))}</span>"
            f"<div class='cal-meta'>"
            f"<div class='cal-date'>{html.escape(date_disp)} · {html.escape(ev.get('time_label', ''))}</div>"
            f"<div class='cal-title'>{html.escape(title_clean)}</div>"
            f"</div>"
            f"<span class='cat-pill {cls}'>{html.escape(cat)}</span>"
            f"</div>"
            f"<details class='cal-details'><summary>メニュー詳細を見る</summary>"
            f"<div class='cal-desc'>{desc_html}</div></details>"
            f"</div>"
        )
    return "\n".join(cards)


def svg_gpx_splits_chart(splits: list[dict[str, Any]], target_pace: float) -> str:
    w, h = 640, 240
    pad_l, pad_r, pad_t, pad_b = 46, 54, 28, 40
    cw = w - pad_l - pad_r
    ch = h - pad_t - pad_b
    if not splits:
        return ""

    paces = [s["pace_min_per_km"] for s in splits] + [target_pace]
    min_pace = max(3.5, min(paces) - 0.45)
    max_pace = max(paces) + 0.45

    def y_pace(p: float) -> float:
        ratio = (max_pace - p) / max(max_pace - min_pace, 0.1)
        return pad_t + ch - ratio * ch

    hrs = [s["avg_hr"] for s in splits if s.get("avg_hr")]
    min_hr = min(hrs) - 10 if hrs else 120
    max_hr = max(hrs) + 10 if hrs else 190

    def y_hr(v: float) -> float:
        return pad_t + ch - ((v - min_hr) / max(max_hr - min_hr, 1)) * ch

    parts = [
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="1kmラップ別ペースと心拍推移">',
        '<defs><linearGradient id="lapBar" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#30D158" stop-opacity="0.9"/>'
        '<stop offset="100%" stop-color="#30D158" stop-opacity="0.3"/>'
        '</linearGradient></defs>',
    ]
    for frac in (0.25, 0.5, 0.75, 1.0):
        yv = pad_t + ch * (1 - frac)
        parts.append(f'<line x1="{pad_l}" y1="{yv:.1f}" x2="{w - pad_r}" y2="{yv:.1f}" stroke="rgba(255,255,255,0.08)" stroke-width="1"/>')

    ty = y_pace(target_pace)
    parts.append(f'<line x1="{pad_l}" y1="{ty:.1f}" x2="{w - pad_r}" y2="{ty:.1f}" stroke="#0A84FF" stroke-width="1.5" stroke-dasharray="4,4"/>')
    parts.append(f'<text x="{w - pad_r + 5}" y="{ty + 4:.1f}" font-size="10" font-weight="600" fill="#64D2FF">目標 {format_pace_prime(target_pace)}</text>')

    step = cw / len(splits)
    bar_w = min(34.0, step * 0.55)
    hr_pts: list[tuple[float, float, int]] = []
    for i, sp in enumerate(splits):
        cx = pad_l + step * (i + 0.5)
        bx = cx - bar_w / 2
        by = y_pace(sp["pace_min_per_km"])
        bh = pad_t + ch - by
        parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="5" fill="url(#lapBar)"/>')
        parts.append(f'<text x="{cx:.1f}" y="{by - 5:.1f}" text-anchor="middle" font-size="10" fill="#A7F3D0">{sp["pace_str"]}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{h - 16}" text-anchor="middle" font-size="10" fill="#98989D">{sp["lap"]}km</text>')
        if sp.get("avg_hr"):
            hr_pts.append((cx, y_hr(sp["avg_hr"]), sp["avg_hr"]))

    if hr_pts:
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in hr_pts)
        parts.append(f'<polyline fill="none" stroke="#FF375F" stroke-width="2.5" points="{poly}"/>')
        for x, y, val in hr_pts:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#FF375F" stroke="#1C1C1E" stroke-width="1.5"/>')
            parts.append(f'<text x="{x:.1f}" y="{y + 14:.1f}" text-anchor="middle" font-size="10" font-weight="600" fill="#FF6482">{val}</text>')

    parts.append(
        '<g transform="translate(46,12)">'
        '<rect x="0" y="0" width="10" height="10" rx="3" fill="#30D158"/>'
        '<text x="14" y="9" font-size="10" fill="#98989D">ラップペース(/km)</text>'
        '<circle cx="116" cy="5" r="4" fill="#FF375F"/>'
        '<text x="124" y="9" font-size="10" fill="#98989D">ラップ平均HR(bpm)</text>'
        '</g>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def render_gpx_section(gpx_runs: list[dict[str, Any]], target_pace: float) -> str:
    if not gpx_runs:
        return """    <section class="card">
      <div class="sec-head">
        <h2>WorkOutDoors 詳細分析（ラップ推移 ＆ 心拍ドリフト）</h2>
        <span class="sec-meta">GPX 未取り込み</span>
      </div>
      <div class="gpx-guide">
        <div class="gpx-guide-title">WorkOutDoors から GPX を書き出すと、1kmごとのラップ推移と後半の心拍ドリフトを自動分析します</div>
        <ol class="gpx-steps">
          <li>iPhone 版 WorkOutDoors の <strong>Workouts</strong> から対象のランを開く</li>
          <li>右上の <strong>共有ボタン → Export GPX</strong> を選択</li>
          <li>Google ドライブの <strong>Gemini_Inbox</strong> フォルダへ保存し、<code>sync_and_build.py</code> を実行</li>
        </ol>
      </div>
    </section>"""

    r = gpx_runs[0]
    drift_str = f"{r['drift_pct']:+.1f}%" if r.get("drift_pct") is not None else "-"
    hr_split_str = (
        f"前半 {r['first_half_hr']} → 後半 {r['second_half_hr']} bpm"
        if r.get("first_half_hr") and r.get("second_half_hr")
        else "-"
    )
    split_rows = "\n".join(
        f"<tr><td class='num-col'>{s['lap']} km</td>"
        f"<td class='num-col'>{s['distance_km']:.2f} km</td>"
        f"<td class='num-col'><span class='pace-pill'>{html.escape(s['pace_str'])}/km</span></td>"
        f"<td class='num-col'>{s.get('avg_hr') or '-'} / {s.get('max_hr') or '-'}</td></tr>"
        for s in r.get("splits", [])
    )
    chart_svg = svg_gpx_splits_chart(r.get("splits", []), target_pace)
    return f"""    <section class="card">
      <div class="sec-head">
        <h2>WorkOutDoors 詳細分析（直近GPX：{html.escape(r['date'])} {html.escape(r['start_time'])}）</h2>
        <span class="sec-meta">{r['distance_km']:.2f} km · {html.escape(r['duration_str'])} · 獲得標高 +{r['elev_gain_m']:.0f} m</span>
      </div>
      <div class="gpx-badges">
        <div class="gpx-stat"><span class="kpi-label">平均ペース / 心拍</span><strong>{html.escape(r['pace_str'])}/km · {r.get('avg_hr') or '-'} bpm</strong></div>
        <div class="gpx-stat"><span class="kpi-label">心拍ドリフト（デカップリング）</span><strong>{drift_str}（{html.escape(r['drift_label'])}）</strong></div>
        <div class="gpx-stat"><span class="kpi-label">前半 vs 後半 平均心拍</span><strong>{html.escape(hr_split_str)}</strong></div>
      </div>
      {chart_svg}
      <details class="full-sched" style="margin-top:10px;">
        <summary>1km ラップ詳細（全 {len(r.get('splits', []))} 区間）を開く</summary>
        <div class="table-wrap" style="display:block; margin-top:8px;">
          <table>
            <thead><tr><th>区間</th><th>距離</th><th>ペース</th><th>平均/最大HR</th></tr></thead>
            <tbody>{split_rows}</tbody>
          </table>
        </div>
      </details>
    </section>"""


def render_html(
    cfg: dict[str, Any],
    history: dict[str, Any],
    schedule_events: list[dict[str, Any]],
    gpx_runs: list[dict[str, Any]],
) -> str:
    summary = history["summary"]
    daily_list = sorted(history["daily"].values(), key=lambda d: d["date"])
    workouts_list = sorted(history["workouts"].values(), key=lambda w: (w["date"], w["duration_sec"]))

    race_date = dt.date.fromisoformat(cfg["race_date"])
    today = dt.date.today()
    days_left = max((race_date - today).days, 0)
    prep_start = dt.date(2026, 11, 21)
    total_days = max((race_date - prep_start).days, 1)
    progress_pct = min(100.0, max(0.0, ((today - prep_start).days / total_days) * 100.0))

    target_pace = cfg["target_pace_min_per_km"]
    target_prime = format_pace_prime(target_pace)

    latest_rhr = next((d["rhr"] for d in reversed(daily_list) if d.get("rhr") is not None), None)
    latest_hrv = next((d["hrv"] for d in reversed(daily_list) if d.get("hrv") is not None), None)
    sleep_recent = [d["sleep_hours"] for d in daily_list[-7:] if d.get("sleep_hours") is not None]
    avg_sleep = sum(sleep_recent) / len(sleep_recent) if sleep_recent else None
    max_dist = max((w["distance_km"] for w in workouts_list), default=0.0)
    total_run_km = sum(w["distance_km"] for w in workouts_list)
    total_runs = len(workouts_list)
    cutoff_7d = (today - dt.timedelta(days=6)).isoformat()
    week_run_km = sum(w["distance_km"] for w in workouts_list if w["date"] >= cutoff_7d)
    latest_w = workouts_list[-1] if workouts_list else None

    weekly_menu, insights = build_coaching_advice(cfg, summary, daily_list, workouts_list)
    today_iso = today.isoformat()
    upcoming_events = [ev for ev in schedule_events if ev["date"] >= today_iso]
    near_events = upcoming_events[:8]
    all_schedule_rows = "\n".join(
        f"<tr><td class='num-col'>{html.escape(ev['date'][5:].replace('-', '/'))} ({html.escape(ev.get('weekday', ''))})</td>"
        f"<td class='num-col'>{html.escape(ev.get('time_label', ''))}</td>"
        f"<td><span class='cat-pill {category_badge_class(ev.get('category', ''))}'>{html.escape(ev.get('category', ''))}</span></td>"
        f"<td>{html.escape(ev['title'].replace('【ラン】', '').replace('【本番】', '🏁 ').strip())}</td></tr>"
        for ev in upcoming_events
    )

    icon_svg = (
        "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 128 128'%3E"
        "%3Crect width='128' height='128' rx='28' fill='%231C1C1E'/%3E"
        "%3Cpath d='M24 92 L52 62 L72 74 L104 34' fill='none' stroke='%230A84FF' stroke-width='10' stroke-linecap='round' stroke-linejoin='round'/%3E"
        "%3Ccircle cx='104' cy='34' r='8' fill='%2330D158'/%3E%3C/svg%3E"
    )

    workout_rows = "\n".join(
        f"<tr><td>{html.escape(w['date'][5:].replace('-', '/'))}</td>"
        f"<td class='num-col'><strong>{w['distance_km']:.2f} km</strong></td>"
        f"<td class='num-col'>{html.escape(w['duration_str'])}</td>"
        f"<td class='num-col'><span class='pace-pill'>{html.escape(w['pace_str'])}/km</span></td>"
        f"<td class='num-col'>{w.get('avg_hr') or '-'} / {w.get('max_hr') or '-'}</td>"
        f"<td class='note-cell'>{html.escape(w.get('note') or '-')}</td></tr>"
        for w in reversed(workouts_list)
    )
    workout_cards_list: list[str] = []
    for w in reversed(workouts_list):
        note_html = f"<div class='wk-note'>{html.escape(w['note'])}</div>" if w.get("note") else ""
        workout_cards_list.append(
            f"<div class='wk-card'>"
            f"<div class='wk-top'><span class='wk-date'>{html.escape(w['date'][5:].replace('-', '/'))}</span>"
            f"<span class='pace-pill'>{html.escape(w['pace_str'])}/km</span></div>"
            f"<div class='wk-main'><strong>{w['distance_km']:.2f} km</strong>"
            f"<span>{html.escape(w['duration_str'])}</span>"
            f"<span>HR {w.get('avg_hr') or '-'}/{w.get('max_hr') or '-'}</span></div>"
            f"{note_html}</div>"
        )
    workout_cards = "\n".join(workout_cards_list)

    menu_html = render_schedule_cards(near_events)
    if not near_events:
        menu_html = "\n".join(
            f"<div class='menu-item'><span class='day-badge'>{html.escape(m['day'])}</span>"
            f"<div><div class='menu-title'>{html.escape(m['title'])}</div>"
            f"<div class='menu-detail'>{html.escape(m['detail'])}</div></div></div>"
            for m in weekly_menu
        )

    insights_html = "\n".join(f"<li>{html.escape(line)}</li>" for line in insights)

    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="apple-mobile-web-app-title" content="RUN管理">
  <link rel="icon" href="{icon_svg}">
  <link rel="apple-touch-icon" href="{icon_svg}">
  <title>{html.escape(cfg['athlete_name'])} Running</title>
  <style>
    :root {{
      --bg: #000000;
      --surface: #1C1C1E;
      --surface-2: #2C2C2E;
      --border: rgba(255, 255, 255, 0.09);
      --text: #F5F5F7;
      --muted: #98989D;
      --tertiary: #636366;
      --blue: #0A84FF;
      --green: #30D158;
      --orange: #FF9F0A;
      --pink: #FF375F;
      --purple: #BF5AF2;
      --teal: #64D2FF;
    }}
    * {{ box-sizing: border-box; -webkit-font-smoothing: antialiased; }}
    body {{
      margin: 0;
      padding: 0 0 max(44px, env(safe-area-inset-bottom));
      background: radial-gradient(1200px 420px at 50% -120px, rgba(10, 132, 255, 0.14), transparent 70%), var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "Hiragino Sans", sans-serif;
      line-height: 1.5;
    }}
    .topbar {{
      position: sticky;
      top: 0;
      z-index: 20;
      background: rgba(28, 28, 30, 0.72);
      backdrop-filter: saturate(180%) blur(20px);
      -webkit-backdrop-filter: saturate(180%) blur(20px);
      border-bottom: 1px solid var(--border);
      padding: max(10px, env(safe-area-inset-top)) 16px 10px;
    }}
    .topbar-inner {{
      max-width: 1200px;
      margin: 0 auto;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
    }}
    .brand {{ font-size: 14px; font-weight: 600; letter-spacing: -0.01em; }}
    .brand span {{ color: var(--muted); font-weight: 400; margin-left: 6px; font-size: 12px; }}
    .pill-goal {{
      font-size: 12px;
      font-weight: 600;
      color: var(--green);
      background: rgba(48, 209, 88, 0.14);
      border: 1px solid rgba(48, 209, 88, 0.30);
      padding: 4px 10px;
      border-radius: 999px;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }}
    .wrap {{ max-width: 1200px; margin: 14px auto 0; padding: 0 12px; display: grid; gap: 12px; }}
    .hero {{
      background: linear-gradient(180deg, #1C1C1E 0%, #141416 100%);
      border: 1px solid var(--border);
      border-radius: 20px;
      padding: 18px;
    }}
    .hero-top {{ display: flex; justify-content: space-between; align-items: center; gap: 14px; flex-wrap: wrap; }}
    .eyebrow {{ font-size: 11.5px; font-weight: 600; color: var(--blue); letter-spacing: 0.02em; }}
    h1 {{ margin: 4px 0 4px; font-size: clamp(19px, 2.5vw, 24px); font-weight: 700; letter-spacing: -0.02em; }}
    .sub {{ color: var(--muted); font-size: 13px; }}
    .countdown {{
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 10px 18px;
      text-align: center;
      min-width: 104px;
    }}
    .countdown .num {{ font-size: 28px; font-weight: 700; color: var(--text); line-height: 1.1; font-variant-numeric: tabular-nums; }}
    .countdown .lbl {{ font-size: 11px; color: var(--muted); margin-top: 2px; }}
    .progress-bar {{ margin-top: 16px; height: 6px; background: var(--surface-2); border-radius: 999px; overflow: hidden; }}
    .progress-fill {{ height: 100%; width: {progress_pct:.1f}%; background: linear-gradient(90deg, var(--blue), var(--green)); border-radius: 999px; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 14px;
    }}
    .kpi-label {{ font-size: 11.5px; font-weight: 500; color: var(--muted); }}
    .kpi-val {{ font-size: clamp(20px, 2.6vw, 26px); font-weight: 700; margin-top: 4px; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }}
    .kpi-sub {{ font-size: 11px; color: var(--teal); margin-top: 4px; font-variant-numeric: tabular-nums; }}
    .kpi-val.accent-blue {{ color: var(--blue); }}
    .kpi-val.accent-green {{ color: var(--green); }}
    .kpi-val.accent-orange {{ color: var(--orange); }}
    .kpi-val.accent-purple {{ color: var(--purple); }}
    .sec-head {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }}
    h2 {{ margin: 0; font-size: 15.5px; font-weight: 600; letter-spacing: -0.01em; }}
    .sec-meta {{ font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }}
    .chart-svg {{ width: 100%; height: auto; display: block; }}
    .charts-grid {{ display: grid; gap: 12px; }}
    .two-col {{ display: grid; gap: 12px; }}
    .roadmap-grid {{ display: grid; grid-template-columns: 1fr; gap: 8px; }}
    .rm-step {{ display: flex; flex-direction: column; align-items: stretch; gap: 6px; }}
    .rm-card {{ background: var(--surface-2); border: 1px solid rgba(255,255,255,0.08); border-radius: 14px; padding: 12px 14px; flex: 1; }}
    .rm-step.is-active .rm-card {{ background: #132944; border-color: var(--blue); }}
    .rm-badge {{ display: inline-block; font-size: 10px; font-weight: 700; padding: 2px 9px; border-radius: 999px; background: #3A3A3C; color: #D1D1D6; margin-bottom: 6px; }}
    .rm-step.is-active .rm-badge {{ background: var(--blue); color: #FFFFFF; }}
    .rm-title {{ font-size: 13.5px; font-weight: 600; color: var(--text); }}
    .rm-vol {{ font-size: 12px; font-weight: 600; color: var(--teal); margin-top: 2px; }}
    .rm-key {{ font-size: 11.5px; color: var(--muted); margin-top: 2px; }}
    .rm-arrow {{ align-self: center; width: 12px; height: 12px; border-right: 2px solid #48484A; border-bottom: 2px solid #48484A; transform: rotate(45deg); margin: 0 0 2px; }}
    .menu-list {{ display: grid; gap: 8px; }}
    .menu-item {{ display: flex; gap: 12px; align-items: center; background: var(--surface-2); border-radius: 12px; padding: 11px 12px; min-height: 44px; }}
    .day-badge {{ width: 32px; height: 32px; border-radius: 9px; background: rgba(10, 132, 255, 0.18); color: var(--blue); font-weight: 700; font-size: 13px; display: grid; place-items: center; flex-shrink: 0; }}
    .menu-title {{ font-size: 13.5px; font-weight: 600; }}
    .menu-detail {{ font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }}
    .insights {{ margin: 0; padding-left: 18px; display: grid; gap: 9px; font-size: 13px; color: #E5E5EA; }}
    .cal-card {{ background: var(--surface-2); border-radius: 13px; padding: 12px; display: grid; gap: 6px; }}
    .cal-head {{ display: flex; align-items: center; gap: 10px; }}
    .cal-meta {{ flex: 1; min-width: 0; }}
    .cal-date {{ font-size: 11.5px; color: var(--muted); font-variant-numeric: tabular-nums; }}
    .cal-title {{ font-size: 13.5px; font-weight: 600; color: var(--text); }}
    .cat-pill {{ font-size: 10.5px; font-weight: 600; padding: 3px 8px; border-radius: 999px; white-space: nowrap; }}
    .cat-key {{ background: rgba(255, 55, 95, 0.16); color: #FF6482; }}
    .cat-long {{ background: rgba(191, 90, 242, 0.16); color: #DA8FFF; }}
    .cat-z2 {{ background: rgba(10, 132, 255, 0.16); color: #64D2FF; }}
    .cat-rec {{ background: rgba(152, 152, 157, 0.18); color: #AEAEB2; }}
    .cat-race {{ background: rgba(48, 209, 88, 0.2); color: var(--green); }}
    .cal-details summary, .full-sched summary {{ min-height: 36px; display: flex; align-items: center; font-size: 12px; font-weight: 600; color: var(--blue); cursor: pointer; user-select: none; }}
    .cal-desc {{ margin-top: 4px; padding-top: 8px; border-top: 1px solid var(--border); font-size: 12px; color: #D1D1D6; line-height: 1.55; }}
    .gpx-guide {{ background: var(--surface-2); border-radius: 13px; padding: 14px; }}
    .gpx-guide-title {{ font-size: 13px; font-weight: 600; color: var(--text); margin-bottom: 8px; }}
    .gpx-steps {{ margin: 0; padding-left: 18px; display: grid; gap: 5px; font-size: 12.5px; color: var(--muted); }}
    .gpx-steps code {{ background: rgba(255,255,255,0.08); padding: 1px 6px; border-radius: 5px; color: var(--teal); }}
    .gpx-badges {{ display: grid; grid-template-columns: 1fr; gap: 8px; margin-bottom: 12px; }}
    .gpx-stat {{ background: var(--surface-2); border-radius: 12px; padding: 10px 12px; display: grid; gap: 2px; }}
    .gpx-stat strong {{ font-size: 14px; color: var(--text); font-variant-numeric: tabular-nums; }}
    .workout-cards {{ display: grid; gap: 8px; }}
    .wk-card {{ background: var(--surface-2); border-radius: 12px; padding: 11px 12px; display: grid; gap: 4px; }}
    .wk-top {{ display: flex; justify-content: space-between; align-items: center; }}
    .wk-date {{ font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }}
    .wk-main {{ display: flex; gap: 12px; align-items: baseline; font-size: 13px; color: #E5E5EA; font-variant-numeric: tabular-nums; }}
    .wk-main strong {{ font-size: 16px; color: var(--text); }}
    .wk-note {{ font-size: 11.5px; color: var(--muted); }}
    .table-wrap {{ display: none; overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ padding: 10px 8px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }}
    th {{ color: var(--muted); font-weight: 500; font-size: 11.5px; }}
    .num-col {{ font-variant-numeric: tabular-nums; }}
    .pace-pill {{ background: rgba(255, 159, 10, 0.15); color: var(--orange); padding: 3px 8px; border-radius: 999px; font-weight: 600; font-size: 12px; }}
    .note-cell {{ white-space: normal; min-width: 150px; color: var(--muted); font-size: 12px; }}
    footer {{ text-align: center; font-size: 11px; color: var(--tertiary); padding-top: 6px; }}

    @media (min-width: 680px) {{
      .wrap {{ padding: 0 20px; gap: 14px; margin-top: 18px; }}
      .card {{ padding: 16px 18px; }}
      .kpi-grid {{ grid-template-columns: repeat(3, 1fr); gap: 12px; }}
      .two-col {{ grid-template-columns: 1fr 1fr; gap: 14px; }}
      .roadmap-grid {{ grid-template-columns: repeat(2, 1fr); gap: 10px; }}
      .rm-arrow {{ display: none; }}
      .workout-cards {{ display: none; }}
      .table-wrap {{ display: block; }}
      .gpx-badges {{ grid-template-columns: repeat(3, 1fr); }}
    }}

    @media (min-width: 1024px) {{
      .wrap {{ padding: 0 24px; gap: 16px; }}
      .charts-grid {{ grid-template-columns: 1fr 1fr; gap: 16px; }}
      .two-col {{ grid-template-columns: 1.15fr 0.85fr; gap: 16px; }}
      .roadmap-grid {{ grid-template-columns: repeat(4, 1fr); gap: 10px; }}
      .rm-step {{ flex-direction: row; align-items: center; gap: 8px; }}
      .rm-arrow {{ display: block; flex-shrink: 0; width: 10px; height: 10px; border-right: 2px solid #48484A; border-top: 2px solid #48484A; border-bottom: none; transform: rotate(45deg); margin: 0; }}
    }}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">{html.escape(cfg['athlete_name'])} Running<span>更新 {html.escape(summary['updated_at'])}</span></div>
      <div class="pill-goal">目標 {html.escape(target_prime)}/km</div>
    </div>
  </header>

  <main class="wrap">
    <section class="hero">
      <div class="hero-top">
        <div>
          <div class="eyebrow">RACE TARGET · 2027.03.13</div>
          <h1>{html.escape(cfg['race_name'])}</h1>
          <div class="sub">目標ペース {html.escape(target_prime)}/km（ハーフ約1時間56分）</div>
        </div>
        <div class="countdown">
          <div class="num">{days_left}</div>
          <div class="lbl">本番まで残り日</div>
        </div>
      </div>
      <div class="progress-bar"><div class="progress-fill"></div></div>
    </section>

    <section class="kpi-grid">
      <div class="card">
        <div class="kpi-label">総走行距離</div>
        <div class="kpi-val accent-blue">{total_run_km:.2f} km</div>
        <div class="kpi-sub">全 {total_runs} 回｜直近7日 {week_run_km:.1f} km</div>
      </div>
      <div class="card">
        <div class="kpi-label">直近ラン平均ペース</div>
        <div class="kpi-val accent-orange">{latest_w['pace_str'] + '/km' if latest_w else '-'}</div>
        <div class="kpi-sub">目標 {html.escape(target_prime)}/km</div>
      </div>
      <div class="card">
        <div class="kpi-label">最長ラン距離</div>
        <div class="kpi-val">{max_dist:.2f} km</div>
        <div class="kpi-sub">ハーフ 21.1 km まであと {max(21.1 - max_dist, 0):.1f} km</div>
      </div>
      <div class="card">
        <div class="kpi-label">VO2max</div>
        <div class="kpi-val accent-green">{summary.get('vo2max') or '-'}</div>
        <div class="kpi-sub">5'30"/km 目安 45–47</div>
      </div>
      <div class="card">
        <div class="kpi-label">最新 安静時心拍 / HRV</div>
        <div class="kpi-val accent-purple">{f"{latest_rhr:.0f}" if latest_rhr else '-'} <span style="font-size:14px;color:#98989D;font-weight:500;">bpm</span> / {f"{latest_hrv:.0f}" if latest_hrv else '-'} <span style="font-size:14px;color:#98989D;font-weight:500;">ms</span></div>
        <div class="kpi-sub">回復・自律神経バランス</div>
      </div>
      <div class="card">
        <div class="kpi-label">直近平均睡眠</div>
        <div class="kpi-val">{f"{avg_sleep:.1f} h" if avg_sleep else '-'}</div>
        <div class="kpi-sub">推奨 7.0 h 以上</div>
      </div>
    </section>

    <section class="charts-grid">
      <div class="card">
        <div class="sec-head">
          <h2>ランニング距離 ＆ 平均ペース推移</h2>
          <span class="sec-meta">累計 {total_run_km:.2f} km · 目標 {html.escape(target_prime)}/km</span>
        </div>
        {svg_distance_pace_chart(workouts_list, target_pace)}
      </div>

      <div class="card">
        <div class="sec-head">
          <h2>心拍ゾーン推移</h2>
          <span class="sec-meta">有酸素ベース帯 140–160 bpm</span>
        </div>
        {svg_hr_chart(workouts_list)}
      </div>
    </section>

    <section class="card">
      <div class="sec-head">
        <h2>日次コンディション（歩行+ラン距離・HRV・安静時心拍）</h2>
        <span class="sec-meta">直近14日間</span>
      </div>
      {svg_condition_chart(daily_list)}
    </section>

    <section class="card">
      <div class="sec-head">
        <h2>{html.escape(target_prime)}/km 達成 4フェーズロードマップ</h2>
        <span class="sec-meta">2026.12 – 2027.03</span>
      </div>
      {render_roadmap_html(today, target_prime)}
    </section>

    {render_gpx_section(gpx_runs, target_pace)}

    <section class="two-col">
      <div class="card">
        <div class="sec-head">
          <h2>直近の予定メニュー</h2>
          <span class="sec-meta">Google カレンダー同期 · {len(upcoming_events)} 件</span>
        </div>
        <div class="menu-list">{menu_html}</div>
      </div>
      <div class="card">
        <div class="sec-head"><h2>コーチング所見</h2></div>
        <ul class="insights">{insights_html}</ul>
        <details class="full-sched" style="margin-top:16px;">
          <summary>全スケジュール（〜3/13 本番：{len(upcoming_events)} 件）を開く</summary>
          <div class="table-wrap" style="margin-top:10px;">
            <table>
              <thead><tr><th>日付</th><th>時間</th><th>種別</th><th>メニュー</th></tr></thead>
              <tbody>{all_schedule_rows}</tbody>
            </table>
          </div>
        </details>
      </div>
    </section>

    <section class="card">
      <div class="sec-head">
        <h2>ワークアウト履歴</h2>
        <span class="sec-meta">全 {total_runs} 件 · 合計 {total_run_km:.2f} km</span>
      </div>
      <div class="workout-cards">{workout_cards}</div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>日付</th><th>距離</th><th>時間</th><th>ペース</th><th>平均/最大HR</th><th>メモ</th></tr></thead>
          <tbody>{workout_rows}</tbody>
        </table>
      </div>
    </section>

    <footer>Generated from Muse Apple Health Summary via Google Drive (Gemini_Inbox)</footer>
  </main>
</body>
</html>
"""


def render_markdown_outputs(cfg: dict[str, Any], history: dict[str, Any], schedule_events: list[dict[str, Any]]) -> tuple[str, str]:
    summary = history["summary"]
    workouts_list = sorted(history["workouts"].values(), key=lambda w: w["date"], reverse=True)
    daily_list = sorted(history["daily"].values(), key=lambda d: d["date"], reverse=True)
    today = dt.date.today()
    days_left = max((dt.date.fromisoformat(cfg["race_date"]) - today).days, 0)
    target_prime = format_pace_prime(cfg["target_pace_min_per_km"])
    total_run_km = sum(w["distance_km"] for w in workouts_list)
    upcoming = [ev for ev in schedule_events if ev["date"] >= today.isoformat()]

    roadmap_md = f"""# {cfg['race_name']} ロードマップ（{cfg['athlete_name']}）

- 本番日：**{cfg['race_date']}**（残り **{days_left}日**）
- 目標：**{target_prime}/km（ハーフ約1時間56分）**
- **総走行距離**：**{total_run_km:.2f} km**（全 {len(workouts_list)} 回）
- 最新更新：{summary['updated_at']}（VO2max: {summary.get('vo2max') or '-'}）

```mermaid
flowchart LR
  P1["Phase 1: 12月<br/>土台作り・週20-25km<br/>有酸素ジョグ+10km"] --> P2["Phase 2: 1月<br/>距離耐性・週28-35km<br/>15km走・心拍150台"]
  P2 --> P3["Phase 3: 2月<br/>ペース定着・週35-45km<br/>{target_prime}閾値・18-20km"]
  P3 --> P4["Phase 4: 3月<br/>調整・3/13本番<br/>目標 {target_prime}/km"]
```

## 直近の予定メニュー（Google カレンダー連携）
| 日付 | 時間 | 種別 | メニュー |
|---|---|---|---|
""" + "\n".join(
        f"| {ev['date']} ({ev.get('weekday', '')}) | {ev.get('time_label', '')} | {ev.get('category', '')} | {ev['title']} |"
        for ev in upcoming[:8]
    ) + """

## 直近ワークアウト
| 日付 | 距離 | 時間 | 平均ペース | 平均/最大HR |
|---|---:|---:|---:|---:|
""" + "\n".join(
        f"| {w['date']} | {w['distance_km']:.2f} km | {w['duration_str']} | {w['pace_str']}/km | {w.get('avg_hr') or '-'} / {w.get('max_hr') or '-'} |"
        for w in workouts_list[:10]
    ) + "\n"

    latest_md = f"""# 最新ランニングサマリー（{summary['updated_at']}）

- **総走行距離**：{total_run_km:.2f} km（全 {len(workouts_list)} 回）
- **目標ペース**：{target_prime}/km
- **VO2max**：{summary.get('vo2max') or '-'}
- **安静時心拍**：{summary.get('rhr_note') or '-'}
- **HRV**：{summary.get('hrv_note') or '-'}

## 直近7日間の日次データ
| 日付 | 安静時心拍 | HRV | 歩数 | 歩行+ラン距離 | 睡眠 |
|---|---:|---:|---:|---:|---:|
""" + "\n".join(
        f"| {d['date']} | {d.get('rhr') or '-'} | {d.get('hrv') or '-'} | {d.get('steps') or '-'} | {d.get('distance_km') or '-'} km | {d.get('sleep_hours') or '-'} h |"
        for d in daily_list[:7]
    ) + "\n"

    return roadmap_md, latest_md


def main() -> None:
    cfg = load_config()
    drive_meta = download_latest_from_drive(cfg)
    raw_text = LATEST_MD_PATH.read_text(encoding="utf-8")
    parsed = parse_muse_markdown(raw_text, cfg["athlete_name"])
    history = merge_history(parsed, drive_meta)

    schedule_events = load_schedule()
    gpx_runs = analyze_gpx.sync_and_analyze(cfg)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    PLANS_DIR.mkdir(parents=True, exist_ok=True)
    DASHBOARD_HTML_PATH.write_text(render_html(cfg, history, schedule_events, gpx_runs), encoding="utf-8")
    roadmap_md, latest_md = render_markdown_outputs(cfg, history, schedule_events)
    ROADMAP_MD_PATH.write_text(roadmap_md, encoding="utf-8")
    LATEST_REPORT_PATH.write_text(latest_md, encoding="utf-8")

    total_run_km = sum(w["distance_km"] for w in history["workouts"].values())
    print(
        f"Synced drive_id={drive_meta['id']} | "
        f"daily={len(history['daily'])} | workouts={len(history['workouts'])} | "
        f"total_km={total_run_km:.2f} | html={DASHBOARD_HTML_PATH}"
    )


if __name__ == "__main__":
    main()
