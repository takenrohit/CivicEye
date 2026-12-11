"""Score System Usability Scale (SUS) responses from a CSV export (Objective O5).

CSV format: participant_id, q1, q2, q3, q4, q5, q6, q7, q8, q9, q10
Each q1..q10 is a 1..5 Likert rating.
SUS formula: 2.5 * (sum(odd_items - 1) + sum(5 - even_items)), range 0..100.

Usage:
    python scripts/eval_sus.py --input sus_responses.csv --out sus_summary.csv
"""
from __future__ import annotations

import argparse
import csv
import statistics


QUESTIONS = [f"q{i}" for i in range(1, 11)]


def score_row(row: dict) -> float:
    """Compute SUS score (0..100) for a single participant response."""
    odd_sum = 0.0
    even_sum = 0.0
    for idx, q in enumerate(QUESTIONS, start=1):
        val = float(row[q])
        if not 1.0 <= val <= 5.0:
            raise ValueError(f"{q} must be between 1 and 5, got {val}")
        if idx % 2 == 1:
            odd_sum += val - 1.0
        else:
            even_sum += 5.0 - val
    return round(2.5 * (odd_sum + even_sum), 2)


def evaluate_sus(rows: list[dict]) -> dict:
    """Compute per-participant and aggregate SUS statistics."""
    scored = []
    for r in rows:
        s = score_row(r)
        scored.append({
            "participant_id": r.get("participant_id", str(len(scored) + 1)),
            "sus_score": s,
        })
    scores = [x["sus_score"] for x in scored]
    return {
        "count": len(scores),
        "mean": round(statistics.mean(scores), 2) if scores else None,
        "median": round(statistics.median(scores), 2) if scores else None,
        "min": min(scores) if scores else None,
        "max": max(scores) if scores else None,
        "rows": scored,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Score SUS usability testing responses")
    parser.add_argument("--input", required=True, help="CSV with participant_id and q1..q10")
    parser.add_argument("--out", default="sus_summary.csv", help="Output CSV path")
    args = parser.parse_args()

    with open(args.input, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    res = evaluate_sus(rows)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["participant_id", "sus_score"])
        writer.writeheader()
        writer.writerows(res["rows"])

    print(f"Participants: {res['count']}")
    if res["count"]:
        print(f"Mean SUS: {res['mean']}  Median: {res['median']}  Range: {res['min']}–{res['max']}")
    print(f"Written to {args.out}")


if __name__ == "__main__":
    main()
