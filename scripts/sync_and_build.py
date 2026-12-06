#!/usr/bin/env python3
"""Sync Muse Apple Health summary from Google Drive and build visual dashboards."""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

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


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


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
    """Return weekly menu items and data-driven coaching insights."""
    latest_w = workouts_list[-1] if workouts_list else None
    sleep_vals = [d["sleep_hours"] for d in daily_list if d.get("sleep_hours") is not None]
    min_sleep = min(sleep_vals) if sleep_vals else None

    insights: list[str] = []
    if latest_w:
        diff_sec = round((latest_w["pace_min_per_km"] - cfg["target_pace_min_per_km"]) * 60)
        insights.append(
            f"直近ロング走（{latest_w['date'][5:].replace('-', '/')}）は "
            f"{latest_w['distance_km']}km を平均 {latest_w['pace_str']}/km（目標 5:41/km まであと {diff_sec:+d}秒/km）。"
            f"10km 走破できたのは大きな前進です。"
        )
        if latest_w.get("avg_hr") and latest_w["avg_hr"] >= 158:
            insights.append(
                f"直近の平均心拍は {latest_w['avg_hr']} bpm（最大 {latest_w.get('max_hr', '-')} bpm）とやや高め。"
                "平日のジョグは平均心拍 140〜150 bpm（キロ 6:40〜7:00）に抑えて有酸素の土台を厚くするのが近道です。"
            )
    if summary.get("vo2max"):
        insights.append(
            f"現在の VO2max は {summary['vo2max']}。ハーフ サブ2の目安（44〜46）に向けて、"
            "12月は距離耐性とジョグの継続で基礎を固めるフェーズです。"
        )
    if min_sleep is not None and min_sleep < 6.0:
        insights.append(
            f"直近で睡眠 {min_sleep:.1f} 時間の日がありました。強いポイント練習の翌日は 7 時間以上の睡眠を優先し、回復を最大化しましょう。"
        )

    weekly_menu = [
        {"day": "火", "title": "イージージョグ 40分", "detail": "5〜6km / 目安 6:45〜7:00/km（心拍 140〜150）"},
        {"day": "木", "title": "ビルドアップ 6km", "detail": "前半 6:30/km → ラスト2km 5:45/km（余裕残し）"},
        {"day": "土", "title": "LSD・ロング走 10〜12km", "detail": "6:30〜6:50/km で会話できるペースを維持"},
        {"day": "日", "title": "完全休養 or ウォーク30分", "detail": "HRV・睡眠を見て疲労抜き"},
    ]
    return weekly_menu, insights


def svg_distance_pace_chart(workouts: list[dict[str, Any]], target_pace: float) -> str:
    w, h = 640, 260
    pad_l, pad_r, pad_t, pad_b = 46, 50, 26, 44
    cw = w - pad_l - pad_r
    ch = h - pad_t - pad_b
    if not workouts:
        return '<svg viewBox="0 0 640 260"><text x="320" y="130" text-anchor="middle" fill="#94a3b8">ワークアウトデータがありません</text></svg>'

    data = workouts[-10:]
    n = len(data)
    max_dist = max(max(d["distance_km"] for d in data), 12.0) * 1.15
    paces = [d["pace_min_per_km"] for d in data] + [target_pace]
    min_pace = max(4.5, min(paces) - 0.5)
    max_pace = max(paces) + 0.5

    def y_dist(v: float) -> float:
        return pad_t + ch - (v / max_dist) * ch

    def y_pace(p: float) -> float:
        # Faster pace (smaller value) higher up
        ratio = (max_pace - p) / max(max_pace - min_pace, 0.1)
        return pad_t + ch - ratio * ch

    parts = [
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="ランニング距離とペース推移">',
        '<defs><linearGradient id="barGrad" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#38bdf8" stop-opacity="0.9"/>'
        '<stop offset="100%" stop-color="#0284c7" stop-opacity="0.45"/>'
        '</linearGradient></defs>',
    ]

    for frac in (0.25, 0.5, 0.75, 1.0):
        yv = pad_t + ch * (1 - frac)
        val = max_dist * frac
        parts.append(f'<line x1="{pad_l}" y1="{yv:.1f}" x2="{w - pad_r}" y2="{yv:.1f}" stroke="#1e293b" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 6}" y="{yv + 4:.1f}" text-anchor="end" font-size="10" fill="#64748b">{val:.0f}km</text>')

    ty = y_pace(target_pace)
    parts.append(
        f'<line x1="{pad_l}" y1="{ty:.1f}" x2="{w - pad_r}" y2="{ty:.1f}" '
        'stroke="#22c55e" stroke-width="1.5" stroke-dasharray="5,4"/>'
    )
    parts.append(
        f'<text x="{w - pad_r + 4}" y="{ty + 4:.1f}" font-size="10" font-weight="600" fill="#22c55e">目標 {format_pace(target_pace)}</text>'
    )

    step = cw / n
    bar_w = min(34.0, step * 0.52)
    pts: list[tuple[float, float, dict[str, Any]]] = []
    for i, item in enumerate(data):
        cx = pad_l + step * (i + 0.5)
        bx = cx - bar_w / 2
        by = y_dist(item["distance_km"])
        bh = pad_t + ch - by
        parts.append(
            f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="5" fill="url(#barGrad)"/>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{by - 5:.1f}" text-anchor="middle" font-size="10" fill="#bae6fd">{item["distance_km"]:.1f}</text>'
        )
        label = item["date"][5:].replace("-", "/")
        parts.append(
            f'<text x="{cx:.1f}" y="{h - 22}" text-anchor="middle" font-size="10" fill="#94a3b8">{label}</text>'
        )
        py = y_pace(item["pace_min_per_km"])
        pts.append((cx, py, item))

    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in pts)
    parts.append(f'<polyline fill="none" stroke="#f59e0b" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" points="{poly}"/>')
    for x, y, item in pts:
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#fbbf24" stroke="#0f172a" stroke-width="1.5"/>')
        parts.append(f'<text x="{x:.1f}" y="{y - 8:.1f}" text-anchor="middle" font-size="10" font-weight="600" fill="#fde68a">{item["pace_str"]}</text>')

    parts.append(
        '<g transform="translate(48,12)">'
        '<rect x="0" y="0" width="10" height="10" rx="2" fill="#38bdf8"/>'
        '<text x="14" y="9" font-size="10" fill="#cbd5e1">距離(km)</text>'
        '<circle cx="76" cy="5" r="4" fill="#fbbf24"/>'
        '<text x="84" y="9" font-size="10" fill="#cbd5e1">平均ペース(/km)</text>'
        '<line x1="170" y1="5" x2="188" y2="5" stroke="#22c55e" stroke-width="2" stroke-dasharray="4,3"/>'
        '<text x="193" y="9" font-size="10" fill="#86efac">サブ2目標 5:41</text>'
        '</g>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def svg_hr_chart(workouts: list[dict[str, Any]]) -> str:
    w, h = 640, 230
    pad_l, pad_r, pad_t, pad_b = 46, 20, 26, 38
    cw = w - pad_l - pad_r
    ch = h - pad_t - pad_b
    data = [d for d in workouts[-10:] if d.get("avg_hr")]
    if not data:
        return '<svg viewBox="0 0 640 230"><text x="320" y="115" text-anchor="middle" fill="#94a3b8">心拍データがありません</text></svg>'

    min_hr, max_hr = 120, 195

    def y_hr(v: float) -> float:
        return pad_t + ch - ((v - min_hr) / (max_hr - min_hr)) * ch

    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="ランニング心拍推移">']
    z_top = y_hr(160)
    z_bot = y_hr(140)
    parts.append(f'<rect x="{pad_l}" y="{z_top:.1f}" width="{cw}" height="{z_bot - z_top:.1f}" fill="#22c55e" fill-opacity="0.10"/>')
    parts.append(f'<text x="{pad_l + 6}" y="{z_top + 13:.1f}" font-size="10" fill="#4ade80">有酸素ベース帯 (140–160 bpm)</text>')

    for tick in (130, 150, 170, 190):
        yv = y_hr(tick)
        parts.append(f'<line x1="{pad_l}" y1="{yv:.1f}" x2="{w - pad_r}" y2="{yv:.1f}" stroke="#1e293b" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 6}" y="{yv + 4:.1f}" text-anchor="end" font-size="10" fill="#64748b">{tick}</text>')

    step = cw / len(data)
    avg_pts: list[tuple[float, float, int]] = []
    max_pts: list[tuple[float, float, int]] = []
    for i, item in enumerate(data):
        cx = pad_l + step * (i + 0.5)
        avg_pts.append((cx, y_hr(item["avg_hr"]), item["avg_hr"]))
        if item.get("max_hr"):
            max_pts.append((cx, y_hr(item["max_hr"]), item["max_hr"]))
        label = item["date"][5:].replace("-", "/")
        parts.append(f'<text x="{cx:.1f}" y="{h - 14}" text-anchor="middle" font-size="10" fill="#94a3b8">{label}</text>')

    if max_pts:
        poly_max = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in max_pts)
        parts.append(f'<polyline fill="none" stroke="#fb7185" stroke-width="2" stroke-dasharray="4,3" points="{poly_max}"/>')
        for x, y, val in max_pts:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="#fb7185"/>')
            parts.append(f'<text x="{x:.1f}" y="{y - 7:.1f}" text-anchor="middle" font-size="9.5" fill="#fda4af">{val}</text>')

    poly_avg = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in avg_pts)
    parts.append(f'<polyline fill="none" stroke="#38bdf8" stroke-width="2.5" points="{poly_avg}"/>')
    for x, y, val in avg_pts:
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#38bdf8" stroke="#0f172a" stroke-width="1.5"/>')
        parts.append(f'<text x="{x:.1f}" y="{y + 14:.1f}" text-anchor="middle" font-size="10" font-weight="600" fill="#bae6fd">{val}</text>')

    parts.append(
        '<g transform="translate(48,12)">'
        '<circle cx="5" cy="5" r="4" fill="#38bdf8"/>'
        '<text x="13" y="9" font-size="10" fill="#cbd5e1">平均心拍</text>'
        '<circle cx="76" cy="5" r="4" fill="#fb7185"/>'
        '<text x="84" y="9" font-size="10" fill="#cbd5e1">最大心拍</text>'
        '</g>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def svg_condition_chart(daily_list: list[dict[str, Any]]) -> str:
    w, h = 640, 240
    pad_l, pad_r, pad_t, pad_b = 42, 42, 26, 40
    cw = w - pad_l - pad_r
    ch = h - pad_t - pad_b
    data = daily_list[-14:]
    if not data:
        return '<svg viewBox="0 0 640 240"><text x="320" y="120" text-anchor="middle" fill="#94a3b8">日次データがありません</text></svg>'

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
        parts.append(f'<line x1="{pad_l}" y1="{yv:.1f}" x2="{w - pad_r}" y2="{yv:.1f}" stroke="#1e293b" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 6}" y="{yv + 4:.1f}" text-anchor="end" font-size="9.5" fill="#64748b">{max_dist * frac:.0f}km</text>')

    hrv_pts: list[tuple[float, float, float]] = []
    rhr_pts: list[tuple[float, float, float]] = []
    for i, item in enumerate(data):
        cx = pad_l + step * (i + 0.5)
        dist = item.get("distance_km") or 0.0
        if dist > 0:
            by = y_dist(dist)
            parts.append(f'<rect x="{cx - bar_w / 2:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{pad_t + ch - by:.1f}" rx="3" fill="#334155"/>')
        if item.get("hrv") is not None:
            hrv_pts.append((cx, y_hrv(item["hrv"]), item["hrv"]))
        if item.get("rhr") is not None:
            rhr_pts.append((cx, y_hrv(item["rhr"]), item["rhr"]))
        if i % 2 == 0 or i == len(data) - 1:
            parts.append(f'<text x="{cx:.1f}" y="{h - 16}" text-anchor="middle" font-size="9.5" fill="#94a3b8">{item["date"][5:].replace("-", "/")}</text>')

    if rhr_pts:
        parts.append(f'<polyline fill="none" stroke="#f97316" stroke-width="2" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _ in rhr_pts)}"/>')
        for x, y, val in rhr_pts:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="#f97316"/>')

    if hrv_pts:
        parts.append(f'<polyline fill="none" stroke="#a855f7" stroke-width="2.5" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _ in hrv_pts)}"/>')
        for x, y, val in hrv_pts:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="#c084fc"/>')
            parts.append(f'<text x="{x:.1f}" y="{y - 7:.1f}" text-anchor="middle" font-size="9" fill="#e9d5ff">{val:.0f}</text>')

    parts.append(
        '<g transform="translate(44,12)">'
        '<rect x="0" y="0" width="10" height="10" rx="2" fill="#475569"/>'
        '<text x="14" y="9" font-size="10" fill="#cbd5e1">歩行+ラン距離</text>'
        '<circle cx="96" cy="5" r="4" fill="#c084fc"/>'
        '<text x="104" y="9" font-size="10" fill="#cbd5e1">HRV(ms)</text>'
        '<circle cx="164" cy="5" r="4" fill="#f97316"/>'
        '<text x="172" y="9" font-size="10" fill="#cbd5e1">安静時心拍(bpm)</text>'
        '</g>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def svg_roadmap_diagram(today: dt.date) -> str:
    phases = [
        ("Phase 1", "12月｜土台作り", "週20–25km", "有酸素ジョグ+10km", (dt.date(2026, 12, 1), dt.date(2026, 12, 31))),
        ("Phase 2", "1月｜距離耐性", "週28–35km", "15km走・心拍150台", (dt.date(2027, 1, 1), dt.date(2027, 1, 31))),
        ("Phase 3", "2月｜ペース定着", "週35–42km", "5:40/km走・18–20km", (dt.date(2027, 2, 1), dt.date(2027, 2, 28))),
        ("Phase 4", "3月｜調整・本番", "テーパリング", "3/13 ハーフ 5:41/km", (dt.date(2027, 3, 1), dt.date(2027, 3, 13))),
    ]
    w, h = 640, 140
    box_w, box_h = 138, 92
    gap = 18
    start_x = 18
    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="サブ2達成ロードマップ図解">']
    for idx, (p_label, title, vol, key_session, date_range) in enumerate(phases):
        x = start_x + idx * (box_w + gap)
        y = 24
        active = date_range[0] <= today <= date_range[1]
        stroke = "#38bdf8" if active else "#334155"
        fill = "#0c4a6e" if active else "#0f172a"
        badge = "NOW" if active else p_label
        badge_bg = "#38bdf8" if active else "#1e293b"
        badge_fg = "#0f172a" if active else "#94a3b8"
        parts.append(f'<rect x="{x}" y="{y}" width="{box_w}" height="{box_h}" rx="10" fill="{fill}" stroke="{stroke}" stroke-width="2"/>')
        parts.append(f'<rect x="{x + 10}" y="{y + 10}" width="48" height="18" rx="9" fill="{badge_bg}"/>')
        parts.append(f'<text x="{x + 34}" y="{y + 22}" text-anchor="middle" font-size="10" font-weight="700" fill="{badge_fg}">{badge}</text>')
        parts.append(f'<text x="{x + 10}" y="{y + 44}" font-size="12" font-weight="700" fill="#f8fafc">{title}</text>')
        parts.append(f'<text x="{x + 10}" y="{y + 62}" font-size="11" fill="#7dd3fc">{vol}</text>')
        parts.append(f'<text x="{x + 10}" y="{y + 79}" font-size="10" fill="#cbd5e1">{key_session}</text>')
        if idx < len(phases) - 1:
            ax1 = x + box_w + 3
            ax2 = x + box_w + gap - 3
            ay = y + box_h / 2
            parts.append(f'<line x1="{ax1}" y1="{ay}" x2="{ax2}" y2="{ay}" stroke="#475569" stroke-width="2"/>')
            parts.append(f'<polygon points="{ax2},{ay} {ax2 - 6},{ay - 4} {ax2 - 6},{ay + 4}" fill="#475569"/>')
    parts.append("</svg>")
    return "\n".join(parts)


def render_html(cfg: dict[str, Any], history: dict[str, Any]) -> str:
    summary = history["summary"]
    daily_list = sorted(history["daily"].values(), key=lambda d: d["date"])
    workouts_list = sorted(history["workouts"].values(), key=lambda w: (w["date"], w["duration_sec"]))

    race_date = dt.date.fromisoformat(cfg["race_date"])
    today = dt.date.today()
    days_left = max((race_date - today).days, 0)
    prep_start = dt.date(2026, 11, 21)
    total_days = max((race_date - prep_start).days, 1)
    progress_pct = min(100.0, max(0.0, ((today - prep_start).days / total_days) * 100.0))

    latest_rhr = next((d["rhr"] for d in reversed(daily_list) if d.get("rhr") is not None), None)
    latest_hrv = next((d["hrv"] for d in reversed(daily_list) if d.get("hrv") is not None), None)
    sleep_recent = [d["sleep_hours"] for d in daily_list[-7:] if d.get("sleep_hours") is not None]
    avg_sleep = sum(sleep_recent) / len(sleep_recent) if sleep_recent else None
    max_dist = max((w["distance_km"] for w in workouts_list), default=0.0)
    cutoff_7d = (today - dt.timedelta(days=6)).isoformat()
    week_run_km = sum(w["distance_km"] for w in workouts_list if w["date"] >= cutoff_7d)
    latest_w = workouts_list[-1] if workouts_list else None

    weekly_menu, insights = build_coaching_advice(cfg, summary, daily_list, workouts_list)

    icon_svg = (
        "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 128 128'%3E"
        "%3Crect width='128' height='128' rx='28' fill='%230f172a'/%3E"
        "%3Cpath d='M24 92 L52 62 L72 74 L104 34' fill='none' stroke='%2338bdf8' stroke-width='10' stroke-linecap='round' stroke-linejoin='round'/%3E"
        "%3Ccircle cx='104' cy='34' r='8' fill='%2322c55e'/%3E%3C/svg%3E"
    )

    workout_rows = "\n".join(
        f"<tr><td>{html.escape(w['date'][5:].replace('-', '/'))}</td>"
        f"<td><strong>{w['distance_km']:.2f} km</strong></td>"
        f"<td>{html.escape(w['duration_str'])}</td>"
        f"<td><span class='pace-pill'>{html.escape(w['pace_str'])}/km</span></td>"
        f"<td>{w.get('avg_hr') or '-'} / {w.get('max_hr') or '-'}</td>"
        f"<td class='note-cell'>{html.escape(w.get('note') or '-')}</td></tr>"
        for w in reversed(workouts_list)
    )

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
  <title>{html.escape(cfg['athlete_name'])} Running Dashboard</title>
  <style>
    :root {{
      --bg: #020617;
      --card: #0f172a;
      --border: #1e293b;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --green: #22c55e;
      --amber: #f59e0b;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: max(16px, env(safe-area-inset-top)) 14px 36px;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Hiragino Sans", "Noto Sans JP", sans-serif;
      line-height: 1.5;
    }}
    .wrap {{ max-width: 920px; margin: 0 auto; display: grid; gap: 14px; }}
    .hero {{
      background: linear-gradient(135deg, #0f172a 0%, #082f49 100%);
      border: 1px solid #1e3a5f;
      border-radius: 16px;
      padding: 18px;
    }}
    .hero-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }}
    .tag {{ font-size: 11px; font-weight: 700; color: #7dd3fc; letter-spacing: .04em; text-transform: uppercase; }}
    h1 {{ margin: 4px 0 4px; font-size: 20px; }}
    .sub {{ color: #cbd5e1; font-size: 13px; }}
    .countdown {{
      background: rgba(15, 23, 42, .8);
      border: 1px solid #38bdf8;
      border-radius: 12px;
      padding: 8px 14px;
      text-align: center;
    }}
    .countdown .num {{ font-size: 26px; font-weight: 800; color: var(--accent); line-height: 1.1; }}
    .countdown .lbl {{ font-size: 11px; color: var(--muted); }}
    .progress-bar {{ margin-top: 12px; height: 8px; background: #0f172a; border-radius: 999px; overflow: hidden; }}
    .progress-fill {{ height: 100%; width: {progress_pct:.1f}%; background: linear-gradient(90deg, #38bdf8, #22c55e); }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; }}
    @media (min-width: 640px) {{ .kpi-grid {{ grid-template-columns: repeat(3, 1fr); }} }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 14px;
    }}
    .kpi-label {{ font-size: 11px; color: var(--muted); }}
    .kpi-val {{ font-size: 22px; font-weight: 800; margin-top: 2px; }}
    .kpi-sub {{ font-size: 11px; color: #7dd3fc; margin-top: 2px; }}
    h2 {{ margin: 0 0 10px; font-size: 15px; display: flex; justify-content: space-between; align-items: center; }}
    .chart-svg {{ width: 100%; height: auto; display: block; }}
    .two-col {{ display: grid; gap: 14px; }}
    @media (min-width: 720px) {{ .two-col {{ grid-template-columns: 1fr 1fr; }} }}
    .menu-list {{ display: grid; gap: 8px; }}
    .menu-item {{ display: flex; gap: 10px; align-items: center; background: #020617; border: 1px solid var(--border); border-radius: 10px; padding: 10px; }}
    .day-badge {{ width: 28px; height: 28px; border-radius: 8px; background: #0c4a6e; color: #7dd3fc; font-weight: 700; font-size: 12px; display: grid; place-items: center; flex-shrink: 0; }}
    .menu-title {{ font-size: 13px; font-weight: 700; }}
    .menu-detail {{ font-size: 12px; color: var(--muted); }}
    .insights {{ margin: 0; padding-left: 18px; display: grid; gap: 8px; font-size: 13px; color: #e2e8f0; }}
    .table-wrap {{ overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
    th, td {{ padding: 8px 6px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }}
    th {{ color: var(--muted); font-weight: 600; font-size: 11px; }}
    .pace-pill {{ background: #1e293b; color: #fde68a; padding: 2px 7px; border-radius: 999px; font-weight: 600; }}
    .note-cell {{ white-space: normal; min-width: 140px; color: var(--muted); font-size: 11.5px; }}
    footer {{ text-align: center; font-size: 11px; color: var(--muted); padding-top: 4px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <section class="hero">
      <div class="hero-top">
        <div>
          <div class="tag">{html.escape(cfg['athlete_name'])} Running Dashboard</div>
          <h1>{html.escape(cfg['race_name'])}</h1>
          <div class="sub">目標：2027-03-13 ハーフ サブ2（平均 {format_pace(cfg['target_pace_min_per_km'])}/km）｜データ更新：{html.escape(summary['updated_at'])}</div>
        </div>
        <div class="countdown">
          <div class="num">{days_left}</div>
          <div class="lbl">本番まで残り日</div>
        </div>
      </div>
      <div class="progress-bar"><div class="progress-fill"></div></div>
    </section>

    <section class="kpi-grid">
      <div class="card"><div class="kpi-label">VO2max</div><div class="kpi-val">{summary.get('vo2max') or '-'}</div><div class="kpi-sub">サブ2目安 44–46</div></div>
      <div class="card"><div class="kpi-label">直近ラン平均ペース</div><div class="kpi-val">{latest_w['pace_str'] + '/km' if latest_w else '-'}</div><div class="kpi-sub">目標 {format_pace(cfg['target_pace_min_per_km'])}/km</div></div>
      <div class="card"><div class="kpi-label">最長ラン距離</div><div class="kpi-val">{max_dist:.2f} km</div><div class="kpi-sub">直近7日計 {week_run_km:.1f} km</div></div>
      <div class="card"><div class="kpi-label">最新 安静時心拍</div><div class="kpi-val">{f"{latest_rhr:.0f} bpm" if latest_rhr else '-'}</div><div class="kpi-sub">低いほど回復良好</div></div>
      <div class="card"><div class="kpi-label">最新 HRV</div><div class="kpi-val">{f"{latest_hrv:.1f} ms" if latest_hrv else '-'}</div><div class="kpi-sub">自律神経リカバリー</div></div>
      <div class="card"><div class="kpi-label">直近平均睡眠</div><div class="kpi-val">{f"{avg_sleep:.1f} h" if avg_sleep else '-'}</div><div class="kpi-sub">推奨 7.0 h 以上</div></div>
    </section>

    <section class="card">
      <h2>ランニング距離 ＆ 平均ペース推移</h2>
      {svg_distance_pace_chart(workouts_list, cfg['target_pace_min_per_km'])}
    </section>

    <section class="card">
      <h2>心拍ゾーン推移（平均・最大心拍）</h2>
      {svg_hr_chart(workouts_list)}
    </section>

    <section class="card">
      <h2>日次コンディション（歩行+ラン距離・HRV・安静時心拍）</h2>
      {svg_condition_chart(daily_list)}
    </section>

    <section class="card">
      <h2>サブ2達成 4フェーズロードマップ</h2>
      {svg_roadmap_diagram(today)}
    </section>

    <section class="two-col">
      <div class="card">
        <h2>今週のおすすめメニュー</h2>
        <div class="menu-list">{menu_html}</div>
      </div>
      <div class="card">
        <h2>データからのコーチング所見</h2>
        <ul class="insights">{insights_html}</ul>
      </div>
    </section>

    <section class="card">
      <h2>ワークアウト履歴（全 {len(workouts_list)} 件）</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>日付</th><th>距離</th><th>時間</th><th>ペース</th><th>平均/最大HR</th><th>メモ</th></tr></thead>
          <tbody>{workout_rows}</tbody>
        </table>
      </div>
    </section>

    <footer>Generated from Muse Apple Health Summary via Google Drive (Gemini_Inbox)</footer>
  </div>
</body>
</html>
"""


def render_markdown_outputs(cfg: dict[str, Any], history: dict[str, Any]) -> tuple[str, str]:
    summary = history["summary"]
    workouts_list = sorted(history["workouts"].values(), key=lambda w: w["date"], reverse=True)
    daily_list = sorted(history["daily"].values(), key=lambda d: d["date"], reverse=True)
    today = dt.date.today()
    days_left = max((dt.date.fromisoformat(cfg["race_date"]) - today).days, 0)

    roadmap_md = f"""# {cfg['race_name']} サブ2ロードマップ（{cfg['athlete_name']}）

- 本番日：**{cfg['race_date']}**（残り **{days_left}日**）
- 目標：**ハーフ 2時間切り（平均 {format_pace(cfg['target_pace_min_per_km'])}/km）**
- 最新更新：{summary['updated_at']}（VO2max: {summary.get('vo2max') or '-'}）

```mermaid
flowchart LR
  P1["Phase 1: 12月<br/>土台作り・週20-25km<br/>有酸素ジョグ+10km"] --> P2["Phase 2: 1月<br/>距離耐性・週28-35km<br/>15km走・心拍150台"]
  P2 --> P3["Phase 3: 2月<br/>ペース定着・週35-42km<br/>5:40/km走・18-20km"]
  P3 --> P4["Phase 4: 3月<br/>調整・3/13本番<br/>目標 5:41/km"]
```

## 直近ワークアウト
| 日付 | 距離 | 時間 | 平均ペース | 平均/最大心拍 |
|---|---:|---:|---:|---:|
""" + "\n".join(
        f"| {w['date']} | {w['distance_km']:.2f} km | {w['duration_str']} | {w['pace_str']}/km | {w.get('avg_hr') or '-'} / {w.get('max_hr') or '-'} |"
        for w in workouts_list[:10]
    ) + "\n"

    latest_md = f"""# 最新ランニングサマリー（{summary['updated_at']}）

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

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    PLANS_DIR.mkdir(parents=True, exist_ok=True)
    DASHBOARD_HTML_PATH.write_text(render_html(cfg, history), encoding="utf-8")
    roadmap_md, latest_md = render_markdown_outputs(cfg, history)
    ROADMAP_MD_PATH.write_text(roadmap_md, encoding="utf-8")
    LATEST_REPORT_PATH.write_text(latest_md, encoding="utf-8")

    print(
        f"Synced drive_id={drive_meta['id']} | "
        f"daily={len(history['daily'])} | workouts={len(history['workouts'])} | "
        f"html={DASHBOARD_HTML_PATH}"
    )


if __name__ == "__main__":
    main()
