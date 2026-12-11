"""Evaluate routing: estimated vs measured trip times for >= 10 test trips.

Usage:
    python scripts/eval_routes.py --trips trips.csv --out results.csv

trips.csv columns: name, origin_lat, origin_lon, dest_lat, dest_lon, measured_seconds
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv

load_dotenv()

from civiceye import create_app  # noqa: E402
from civiceye.services.routing.graph import road_graph  # noqa: E402
from civiceye.services.routing.planner import plan  # noqa: E402
from civiceye.services.routing.cost import RoutingContext  # noqa: E402


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def evaluate_trips(trips: list[dict], k: int = 3) -> list[dict]:
    """Run the routing engine for each trip and compare vs measured time."""
    results = []
    ctx = RoutingContext(now=_utcnow_naive(), time_of_day="peak")

    for t in trips:
        name = t["name"]
        routes = plan(
            float(t["origin_lat"]), float(t["origin_lon"]),
            float(t["dest_lat"]), float(t["dest_lon"]),
            road_graph, ctx, k=k,
        )
        if not routes:
            results.append({
                "name": name,
                "estimated_seconds": None,
                "estimated_minutes": None,
                "measured_seconds": t.get("measured_seconds"),
                "measured_minutes": round(t.get("measured_seconds", 0) / 60, 1) if t.get("measured_seconds") else None,
                "error_seconds": None,
                "error_percent": None,
                "route_found": False,
                "explanation": "No route found",
            })
            continue

        recommended = routes[0]
        est = recommended.estimated_seconds
        measured = t.get("measured_seconds")
        error_sec = None
        error_pct = None
        if measured:
            error_sec = est - measured
            error_pct = (error_sec / measured) * 100 if measured else None

        results.append({
            "name": name,
            "estimated_seconds": round(est, 1),
            "estimated_minutes": round(est / 60, 1),
            "measured_seconds": measured,
            "measured_minutes": round(measured / 60, 1) if measured else None,
            "error_seconds": round(error_sec, 1) if error_sec is not None else None,
            "error_percent": round(error_pct, 1) if error_pct is not None else None,
            "route_found": True,
            "explanation": recommended.explanation,
            "distance_m": recommended.distance_m,
            "baseline_seconds": next((r.estimated_seconds for r in routes if r.baseline), None),
        })
    return results


def write_csv(results: list[dict], out_path: str) -> None:
    fieldnames = [
        "name", "estimated_minutes", "measured_minutes",
        "error_seconds", "error_percent", "route_found",
        "distance_m", "baseline_minutes", "explanation",
    ]
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in results:
            writer.writerow({
                "name": r["name"],
                "estimated_minutes": r["estimated_minutes"],
                "measured_minutes": r["measured_minutes"],
                "error_seconds": r["error_seconds"],
                "error_percent": r["error_percent"],
                "route_found": r["route_found"],
                "distance_m": r["distance_m"],
                "baseline_minutes": round(r["baseline_seconds"] / 60, 1) if r["baseline_seconds"] else None,
                "explanation": r["explanation"],
            })


def mae_mape(results: list[dict]) -> tuple[float | None, float | None]:
    """Mean Absolute Error and Mean Absolute Percentage Error vs measured."""
    errors = [abs(r["error_seconds"]) for r in results if r["error_seconds"] is not None]
    pcts = [abs(r["error_percent"]) for r in results if r["error_percent"] is not None]
    mae = sum(errors) / len(errors) if errors else None
    mape = sum(pcts) / len(pcts) if pcts else None
    return mae, mape


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate routing vs measured trips")
    parser.add_argument("--trips", required=True, help="CSV of test trips")
    parser.add_argument("--out", default="route_eval_results.csv", help="Output CSV path")
    parser.add_argument("--k", type=int, default=3, help="Number of alternatives")
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        if not road_graph.loaded:
            graph_path = os.path.join(app.instance_path, "graph", "study_area.graphml")
            if os.path.exists(graph_path):
                from civiceye.services.routing.graph import load_road_graph
                load_road_graph(graph_path)

        trips = []
        with open(args.trips, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                trips.append(row)

        results = evaluate_trips(trips, k=args.k)
        write_csv(results, args.out)

        mae, mape = mae_mape(results)
        found = sum(1 for r in results if r["route_found"])
        print(f"Evaluated {len(results)} trips: {found} routes found")
        if mae is not None:
            print(f"MAE: {mae:.1f} s  MAPE: {mape:.1f}%")
        print(f"Results written to {args.out}")


if __name__ == "__main__":
    main()
