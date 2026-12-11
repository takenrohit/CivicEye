"""Evaluate vehicle counting: automated vs manual counts per clip window.

Produces MAE / MAPE per class and overall PCU, saved as CSV for the report.

Usage:
    python scripts/eval_counts.py --manual manual_counts.csv --out eval_counts.csv

manual_counts.csv columns: clip_id, window_start_s, car, motorcycle, bus, truck, auto
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv

load_dotenv()

from civiceye import create_app  # noqa: E402
from civiceye.extensions import db  # noqa: E402
from civiceye.models import TrafficCount, TrafficJob  # noqa: E402

VEHICLE_CLASSES = ("car", "motorcycle", "bus", "truck", "auto")

PCU_WEIGHTS = {
    "motorcycle": 0.5,
    "car": 1.0,
    "auto": 0.8,
    "bus": 2.5,
    "truck": 2.5,
}


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def load_manual(path: str) -> dict[tuple[str, float], dict]:
    """Load manual counts keyed by (clip_id, window_start_s)."""
    data = {}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            key = (row["clip_id"], float(row["window_start_s"]))
            data[key] = {
                c: int(row.get(c, 0) or 0) for c in VEHICLE_CLASSES
            }
    return data


def load_automated(job_id: int) -> dict[float, dict]:
    """Load automated TrafficCount rows for a job keyed by window_start_s."""
    from civiceye import create_app
    app = create_app()
    with app.app_context():
        rows = db.session.execute(
            db.select(TrafficCount).where(TrafficCount.job_id == job_id)
        ).scalars().all()
    data = {}
    for r in rows:
        data[r.window_start_s] = {
            c: int(r.per_class.get(c, 0) or 0) for c in VEHICLE_CLASSES
        }
        data[r.window_start_s]["pcu"] = float(r.pcu or 0.0)
        data[r.window_start_s]["stopped_ratio"] = float(r.stopped_ratio or 0.0)
    return data


def pcu(counts: dict) -> float:
    return sum(PCU_WEIGHTS.get(c, 1.0) * counts.get(c, 0) for c in VEHICLE_CLASSES)


def evaluate(manual: dict, automated: dict) -> list[dict]:
    """Compare manual vs automated counts. Returns per-window comparison rows."""
    rows = []
    for key, m in manual.items():
        clip_id, ws = key
        a = automated.get(ws, {c: 0 for c in VEHICLE_CLASSES})
        row = {"clip_id": clip_id, "window_start_s": ws}
        for c in VEHICLE_CLASSES:
            mv = m.get(c, 0)
            av = a.get(c, 0)
            row[f"{c}_manual"] = mv
            row[f"{c}_auto"] = av
            row[f"{c}_abs_err"] = abs(mv - av)
            row[f"{c}_pct_err"] = (abs(mv - av) / mv * 100) if mv else None
        m_pcu = pcu(m)
        a_pcu = a.get("pcu", pcu(a))
        row["pcu_manual"] = round(m_pcu, 2)
        row["pcu_auto"] = round(a_pcu, 2)
        row["pcu_abs_err"] = round(abs(m_pcu - a_pcu), 2)
        row["pcu_pct_err"] = round((abs(m_pcu - a_pcu) / m_pcu * 100), 1) if m_pcu else None
        rows.append(row)
    return rows


def summary(rows: list[dict]) -> dict:
    """Aggregate MAE / MAPE across all windows."""
    out = {}
    for c in VEHICLE_CLASSES:
        errs = [r[f"{c}_abs_err"] for r in rows]
        pcts = [r[f"{c}_pct_err"] for r in rows if r[f"{c}_pct_err"] is not None]
        out[f"{c}_mae"] = round(sum(errs) / len(errs), 2) if errs else None
        out[f"{c}_mape"] = round(sum(pcts) / len(pcts), 1) if pcts else None
    pcu_errs = [r["pcu_abs_err"] for r in rows]
    pcu_pcts = [r["pcu_pct_err"] for r in rows if r["pcu_pct_err"] is not None]
    out["pcu_mae"] = round(sum(pcu_errs) / len(pcu_errs), 2) if pcu_errs else None
    out["pcu_mape"] = round(sum(pcu_pcts) / len(pcu_pcts), 1) if pcu_pcts else None
    out["windows"] = len(rows)
    return out


def write_csv(rows: list[dict], out_path: str) -> None:
    if not rows:
        return
    fieldnames = list(rows[0].keys())
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate counting vs manual ground truth")
    parser.add_argument("--manual", required=True, help="CSV of manual counts")
    parser.add_argument("--job", type=int, required=True, help="TrafficJob id with automated counts")
    parser.add_argument("--out", default="eval_counts.csv", help="Output CSV path")
    args = parser.parse_args()

    manual = load_manual(args.manual)
    automated = load_automated(args.job)
    rows = evaluate(manual, automated)
    write_csv(rows, args.out)
    s = summary(rows)
    print(f"Compared {s['windows']} windows")
    for c in VEHICLE_CLASSES:
        print(f"  {c}: MAE={s[f'{c}_mae']}  MAPE={s[f'{c}_mape']}%")
    print(f"  PCU: MAE={s['pcu_mae']}  MAPE={s['pcu_mape']}%")
    print(f"Written to {args.out}")


if __name__ == "__main__":
    main()
