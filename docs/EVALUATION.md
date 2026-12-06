# Evaluation Methodology (Phase 5)

Covers synopsis objectives O2 (vehicle counting MAE/MAPE), O3 (routing estimated vs measured),
and O5 (survey + SUS usability).

---
## 1. Route Evaluation (O3 — Congestion-aware Dijkstra)

Compare the routing engine's estimated time vs real measured time on ≥ 10 test trips.
Also compares against a distance-only baseline.

### Test trip CSV format (`scripts/test_trips_sample.csv`)

| Column | Description |
|---|---|
| name | Human-readable trip label |
| origin_lat / origin_lon | Start point (WGS84) |
| dest_lat / dest_lon | End point (WGS84) |
| measured_seconds | Real measured time (from field test, in seconds) |

### Run

```
flask eval-routes --trips scripts/test_trips_sample.csv --out route_eval_results.csv --k 3
```

Or directly:
```
python scripts/eval_routes.py --trips scripts/test_trips_sample.csv --out route_eval_results.csv
```

### Output CSV columns

| Column | Meaning |
|---|---|
| estimated_minutes | Engine estimate |
| measured_minutes | Real measured time |
| error_seconds | Estimated − measured (s) |
| error_percent | % error vs measured |
| route_found | Whether a route exists |
| distance_m | Route distance |
| baseline_minutes | Distance-only baseline time |
| explanation | Human-readable "why this route" |

### Aggregate metrics

- **MAE** = mean(|estimated − measured|) in seconds
- **MAPE** = mean(|estimated − measured| / measured) in %

Target: demonstrate that the congestion-aware route differs from the baseline when congestion
reports/observations are present (objective O3 acceptance test).

---

## 2. Vehicle Counting Evaluation (O2 — YOLO + OpenCV)

Compare automated vehicle counts vs manual ground truth on ≥ 6 video clips.

### Manual count CSV format

| Column | Description |
|---|---|
| clip_id | Video clip identifier |
| window_start_s | Start of counting window (seconds into video) |
| car / motorcycle / bus / truck / auto | Manual count per class |

### Run

```
python scripts/eval_counts.py --manual manual_counts.csv --job <traffic_job_id> --out eval_counts.csv
```

### Output

Per-window comparison (manual vs automated, abs error, % error per class + PCU) plus summary
MAE/MAPE per class and overall PCU.

### PCU weights (per architecture.md)

| Class | PCU weight |
|---|---|
| motorcycle | 0.5 |
| car | 1.0 |
| auto | 0.8 |
| bus | 2.5 |
| truck | 2.5 |

---

## 3. Survey & Usability (O5)

- **Survey:** 30–50 respondents via Google Forms (link in MANUAL_WORK.md)
- **Usability:** ≥ 15 users complete SUS (System Usability Scale)
- **Awareness session:** dated photos with consent, attendance record

SUS scoring: 10 questions, 1–5 Likert. Score = 2.5 × (sum of odd-item scores − 5 + 25 − sum of even-item scores).
Range 0–100; ≥ 68 is above average.

See `MANUAL_WORK.md` for the survey/awareness checklist and evidence folder.

---

## 4. Test Trip Template

Copy `scripts/test_trips_sample.csv` and fill in real measured times from field tests around the
DSCE / Kumaraswamy Layout pilot area (~1–2 km radius). Each trip should be driven/rided at least
once in peak and once in off-peak conditions.

---

## 5. Honesty Rules (from plan.md §7)

- Say **"periodic video observation"**, never "live traffic".
- Show **"observed N min ago"** on every congestion tag.
- Every number in the report must come from an actual run with stated test conditions.
- Demo data stays labelled **DEMO**.
