#!/usr/bin/env python3
"""Sync WorkOutDoors GPX files from Google Drive (Gemini_Inbox) and analyze splits & cardiac drift."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
GPX_DIR = DATA_DIR / "gpx"
GPX_SUMMARY_PATH = DATA_DIR / "gpx_summary.json"


def run_cmd(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\nstderr: {proc.stderr}")
    return proc.stdout


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def format_pace(pace_min: float) -> str:
    minutes = int(pace_min)
    seconds = round((pace_min - minutes) * 60)
    if seconds == 60:
        minutes += 1
        seconds = 0
    return f"{minutes}:{seconds:02d}"


def format_duration(sec: float) -> str:
    sec_i = max(int(round(sec)), 0)
    h, rem = divmod(sec_i, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def parse_iso_time(text: str) -> dt.datetime | None:
    s = text.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return dt.datetime.fromisoformat(s)
    except ValueError:
        return None


def local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def sync_gpx_from_drive(folder_id: str) -> list[Path]:
    """Download any new .gpx files from Gemini_Inbox into data/gpx/."""
    GPX_DIR.mkdir(parents=True, exist_ok=True)
    raw = run_cmd([
        "gdrive",
        "readonly",
        "search",
        "--parent-id",
        folder_id,
        "--name-contains",
        ".gpx",
        "--json",
    ])
    items = json.loads(raw)
    if not isinstance(items, list):
        return []

    downloaded: list[Path] = []
    for item in items:
        name = item.get("name", "")
        if not name.lower().endswith(".gpx"):
            continue
        file_id = item["id"]
        safe_name = f"{file_id[:8]}_{Path(name).name}"
        out_path = GPX_DIR / safe_name
        if not out_path.exists():
            run_cmd(["gdrive", "readonly", "download", file_id, "--out", str(out_path)])
        downloaded.append(out_path)
    return downloaded


def parse_gpx_file(gpx_path: Path) -> dict[str, Any]:
    """Parse trackpoints, 1km splits, elevation gain, and cardiac drift (without storing raw coords)."""
    tree = ET.parse(gpx_path)
    root = tree.getroot()

    points: list[dict[str, Any]] = []
    for elem in root.iter():
        if local_tag(elem.tag) != "trkpt":
            continue
        lat = float(elem.attrib["lat"])
        lon = float(elem.attrib["lon"])
        ele: float | None = None
        t: dt.datetime | None = None
        hr: int | None = None
        for child in elem.iter():
            tag = local_tag(child.tag)
            txt = (child.text or "").strip()
            if not txt:
                continue
            if tag == "ele":
                try:
                    ele = float(txt)
                except ValueError:
                    pass
            elif tag == "time":
                t = parse_iso_time(txt)
            elif tag == "hr":
                try:
                    hr = int(float(txt))
                except ValueError:
                    pass
        if t is not None:
            points.append({"lat": lat, "lon": lon, "ele": ele, "time": t, "hr": hr})

    if len(points) < 2:
        raise ValueError(f"GPX トラックポイントが不足しています: {gpx_path}")

    segments: list[dict[str, Any]] = []
    total_dist_m = 0.0
    total_time_s = 0.0
    elev_gain_m = 0.0

    for i in range(1, len(points)):
        p0, p1 = points[i - 1], points[i]
        dt_s = (p1["time"] - p0["time"]).total_seconds()
        if dt_s <= 0 or dt_s > 60:
            continue
        d_m = haversine_m(p0["lat"], p0["lon"], p1["lat"], p1["lon"])
        if p0["ele"] is not None and p1["ele"] is not None:
            diff_e = p1["ele"] - p0["ele"]
            if diff_e > 0.3:
                elev_gain_m += diff_e
        total_dist_m += d_m
        total_time_s += dt_s
        segments.append({
            "cum_dist_m": total_dist_m,
            "cum_time_s": total_time_s,
            "d_m": d_m,
            "dt_s": dt_s,
            "hr": p1["hr"] if p1["hr"] is not None else p0["hr"],
        })

    if total_dist_m <= 0 or total_time_s <= 0:
        raise ValueError(f"有効な移動区間がありません: {gpx_path}")

    # Build 1km splits
    splits: list[dict[str, Any]] = []
    lap_idx = 1
    lap_start_dist = 0.0
    lap_start_time = 0.0
    lap_hrs: list[int] = []

    for seg in segments:
        if seg["hr"] is not None:
            lap_hrs.append(seg["hr"])
        if seg["cum_dist_m"] >= lap_idx * 1000.0:
            lap_dist_m = seg["cum_dist_m"] - lap_start_dist
            lap_time_s = seg["cum_time_s"] - lap_start_time
            pace_min = (lap_time_s / 60.0) / (lap_dist_m / 1000.0)
            splits.append({
                "lap": lap_idx,
                "distance_km": round(lap_dist_m / 1000.0, 2),
                "duration_str": format_duration(lap_time_s),
                "pace_min_per_km": round(pace_min, 2),
                "pace_str": format_pace(pace_min),
                "avg_hr": round(sum(lap_hrs) / len(lap_hrs)) if lap_hrs else None,
                "max_hr": max(lap_hrs) if lap_hrs else None,
            })
            lap_idx += 1
            lap_start_dist = seg["cum_dist_m"]
            lap_start_time = seg["cum_time_s"]
            lap_hrs = []

    rem_dist = total_dist_m - lap_start_dist
    rem_time = total_time_s - lap_start_time
    if rem_dist >= 100.0 and rem_time > 0:
        pace_min = (rem_time / 60.0) / (rem_dist / 1000.0)
        splits.append({
            "lap": lap_idx,
            "distance_km": round(rem_dist / 1000.0, 2),
            "duration_str": format_duration(rem_time),
            "pace_min_per_km": round(pace_min, 2),
            "pace_str": format_pace(pace_min),
            "avg_hr": round(sum(lap_hrs) / len(lap_hrs)) if lap_hrs else None,
            "max_hr": max(lap_hrs) if lap_hrs else None,
        })

    # Cardiac drift (Pa:Hr decoupling) excluding initial 10% warmup
    warmup_cutoff = total_time_s * 0.10
    main_segs = [s for s in segments if s["cum_time_s"] >= warmup_cutoff and s["hr"]]
    drift_pct: float | None = None
    hr_rise_bpm: float | None = None
    first_half_hr: int | None = None
    second_half_hr: int | None = None
    drift_label = "心拍データ不足"

    if len(main_segs) >= 10:
        mid_time = warmup_cutoff + (total_time_s - warmup_cutoff) / 2.0
        h1 = [s for s in main_segs if s["cum_time_s"] <= mid_time]
        h2 = [s for s in main_segs if s["cum_time_s"] > mid_time]
        if h1 and h2:
            t1 = sum(s["dt_s"] for s in h1)
            t2 = sum(s["dt_s"] for s in h2)
            d1 = sum(s["d_m"] for s in h1)
            d2 = sum(s["d_m"] for s in h2)
            hr1 = sum(s["hr"] * s["dt_s"] for s in h1) / t1
            hr2 = sum(s["hr"] * s["dt_s"] for s in h2) / t2
            ef1 = (d1 / (t1 / 60.0)) / hr1
            ef2 = (d2 / (t2 / 60.0)) / hr2
            if ef1 > 0:
                drift_pct = round(((ef1 - ef2) / ef1) * 100.0, 1)
                hr_rise_bpm = round(hr2 - hr1, 1)
                first_half_hr = round(hr1)
                second_half_hr = round(hr2)
                if drift_pct < 5.0:
                    drift_label = "有酸素ベース良好（安定）"
                elif drift_pct <= 8.0:
                    drift_label = "軽度のドリフト（標準）"
                else:
                    drift_label = "後半疲労（ペース・補給見直し）"

    all_hrs = [s["hr"] for s in segments if s["hr"] is not None]
    start_jst = points[0]["time"].astimezone(dt.timezone(dt.timedelta(hours=9)))
    avg_pace_min = (total_time_s / 60.0) / (total_dist_m / 1000.0)

    return {
        "file": gpx_path.name,
        "date": start_jst.date().isoformat(),
        "start_time": start_jst.strftime("%H:%M"),
        "distance_km": round(total_dist_m / 1000.0, 2),
        "duration_sec": round(total_time_s),
        "duration_str": format_duration(total_time_s),
        "pace_min_per_km": round(avg_pace_min, 2),
        "pace_str": format_pace(avg_pace_min),
        "avg_hr": round(sum(all_hrs) / len(all_hrs)) if all_hrs else None,
        "max_hr": max(all_hrs) if all_hrs else None,
        "elev_gain_m": round(elev_gain_m, 1),
        "drift_pct": drift_pct,
        "hr_rise_bpm": hr_rise_bpm,
        "first_half_hr": first_half_hr,
        "second_half_hr": second_half_hr,
        "drift_label": drift_label,
        "splits": splits,
    }


def sync_and_analyze(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        sync_gpx_from_drive(cfg["drive_folder_id"])
    except Exception as exc:
        print(f"GPX Drive sync skipped: {exc}")

    GPX_DIR.mkdir(parents=True, exist_ok=True)
    runs: list[dict[str, Any]] = []
    for path in sorted(GPX_DIR.glob("*.gpx")):
        try:
            runs.append(parse_gpx_file(path))
        except Exception as exc:
            print(f"GPX parse warning ({path.name}): {exc}")

    runs.sort(key=lambda r: (r["date"], r["start_time"]), reverse=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    GPX_SUMMARY_PATH.write_text(json.dumps(runs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return runs


def run_self_test() -> None:
    """Verify 1km split, HR parsing, and cardiac drift calculation with a synthetic 3.2km GPX."""
    base_time = dt.datetime(2026, 12, 9, 7, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))
    lat = 32.4635
    lon0 = 130.2007
    # ~10 m per second? No, ~3.03 m/s (5:30/km) -> 10s step = 30.3m
    # 1 deg lon at lat 32.4635 ~= 93,970 m -> 30.3 m ~= 0.0003224 deg
    dlon = 0.0003224
    trkpts = []
    for i in range(106):  # 1050 sec (~3.18 km)
        t = (base_time + dt.timedelta(seconds=i * 10)).isoformat()
        hr = 142 if i < 55 else 156  # Simulate slight drift in second half
        cur_lon = lon0 + i * dlon
        trkpts.append(
            f'<trkpt lat="{lat:.6f}" lon="{cur_lon:.6f}"><ele>5.0</ele><time>{t}</time>'
            f'<extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>{hr}</gpxtpx:hr></gpxtpx:TrackPointExtension></extensions></trkpt>'
        )
    xml_str = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1" '
        'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">'
        f'<trk><name>Test</name><trkseg>{"".join(trkpts)}</trkseg></trk></gpx>'
    )
    with tempfile.NamedTemporaryFile("w", suffix=".gpx", delete=False, encoding="utf-8") as tf:
        tf.write(xml_str)
        tmp_path = Path(tf.name)
    try:
        res = parse_gpx_file(tmp_path)
        assert 3.0 <= res["distance_km"] <= 3.3, f"unexpected distance: {res['distance_km']}"
        assert len(res["splits"]) >= 3, f"unexpected splits: {len(res['splits'])}"
        assert res["avg_hr"] is not None and 145 <= res["avg_hr"] <= 152, f"unexpected avg_hr: {res['avg_hr']}"
        assert res["drift_pct"] is not None and res["drift_pct"] > 5.0, f"unexpected drift: {res['drift_pct']}"
        print("SELF-TEST PASSED:", json.dumps({
            "distance_km": res["distance_km"],
            "pace_str": res["pace_str"],
            "splits_count": len(res["splits"]),
            "avg_hr": res["avg_hr"],
            "drift_pct": res["drift_pct"],
            "drift_label": res["drift_label"],
        }, ensure_ascii=False))
    finally:
        tmp_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="WorkOutDoors GPX 同期・詳細解析")
    parser.add_argument("--self-test", action="store_true", help="合成GPXで単体テストを実行")
    args = parser.parse_args()
    if args.self_test:
        run_self_test()
        return

    cfg = json.loads((ROOT_DIR / "config.json").read_text(encoding="utf-8"))
    runs = sync_and_analyze(cfg)
    print(f"GPX runs analyzed: {len(runs)}")


if __name__ == "__main__":
    main()
