# CivicEye
An AI-Based Traffic, Pothole and Civic Complaint Analysis System

DSCE Information Science and Engineering community project, academic year 2026–27.
Study area: about 1.5 km around DSCE, Kumaraswamy Layout, Bengaluru (pilot permissions not yet obtained).
Primary SDG alignment: SDG 11, Sustainable Cities and Communities.

> **Academic decision-support prototype.** Not an official government complaint portal, navigation
> service, emergency service or traffic-control system, and it does not guarantee civic repairs.
> Reviewer/"officer" accounts are simulated project roles.

## What it does

CivicEye combines a **civic complaint portal**, a **public road-condition map**, an **OpenCV + YOLO traffic-video congestion pipeline**, and a **report- and congestion-aware Dijkstra route planner**:

```
1. Complaints → Routing:
   citizen photo + location → reviewer confirms category & risk → synced to road segment
   → Dijkstra route planner penalises that road → recommended route avoids it
   → complaint resolved → penalty removed, normal route returns

2. Traffic Video → Congestion → Routing:
   staff viewpoint + video clip → OpenCV decode/ROI mask + YOLOv8n vehicle detection
   → centroid tracking + PCU/min & stopped ratio → TrafficObservation (low/med/high)
   → public road map (/map) + Dijkstra congestion multiplier (/navigate)
```

| Feature | Kind | State |
|---|---|---|
| Accounts, roles, complaint submission with photos, tracking, review workflow, notifications, reopening, feedback | Operational | Working |
| Route planner (`/navigate`): recommended route, alternatives and shortest-distance baseline, with reasons | Dijkstra on OpenStreetMap roads (not AI) | Working |
| Confirmed potholes/waterlogging change routes (penalty 30–300 s by reviewed risk 1–5) | Rule-based (`sync-routing`) | Working |
| Quick road reports (`/reports`) without a photo (traffic, blocked lane, etc.), confirm/dismiss votes, auto-expiry | Rule-based | Working |
| Public road map (`/map`) with road segments, congestion levels, and active reports | Operational | Working |
| OpenCV + YOLO traffic congestion pipeline (`/staff/traffic/` & worker): vehicle counting, PCU/min, stopped ratio, annotated preview | Pretrained YOLOv8n (`ultralytics`) + OpenCV | Working (requires `opencv-python` & `ultralytics`) |
| Category suggestion from the description | **Keyword rule** (not AI, not evaluated) | Working |
| Priority score `P = 0.45R + 0.25L + 0.20A + 0.10C` | Rule-based, human-reviewed inputs | Working |
| **Pothole detection from photos / camera feed** | Trained AI | **Not built yet.** The app shows "AI unavailable" and a reviewer decides |
| Demo data | Synthetic, labelled DEMO everywhere | `seed-demo` command |

How complaint photos and reports feed into routing is explained in
[docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Setup

Requires Python 3.11+ and internet access for the initial OpenStreetMap road download, map tiles, and optional YOLO weights.

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

# Optional (required for OpenCV + YOLO traffic video congestion pipeline):
pip install -r requirements-traffic.txt

cp .env.example .env
python -c "import secrets; print('CIVICEYE_SECRET_KEY=' + secrets.token_hex(32))" >> .env

flask --app wsgi db upgrade          # create / migrate the SQLite database
flask --app wsgi init-departments    # simulated departments + category mapping
flask --app wsgi build-graph         # download ~1.5 km of roads around DSCE (OpenStreetMap)
flask --app wsgi create-admin        # prompts for email and hidden password
flask --app wsgi seed-demo --count 40 --yes   # optional synthetic DEMO data; prints demo passwords
flask --app wsgi sync-routing        # link confirmed complaints to roads
flask --app wsgi run                 # http://127.0.0.1:5000
```

### Windows PowerShell

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt

# Optional (required for OpenCV + YOLO traffic video congestion pipeline):
.\.venv\Scripts\python -m pip install -r requirements-traffic.txt

Copy-Item .env.example .env
# Generate and paste CIVICEYE_SECRET_KEY into .env:
.\.venv\Scripts\python -c "import secrets; print(secrets.token_hex(32))"

.\.venv\Scripts\flask --app wsgi db upgrade
.\.venv\Scripts\flask --app wsgi init-departments
.\.venv\Scripts\flask --app wsgi build-graph
.\.venv\Scripts\flask --app wsgi create-admin
.\.venv\Scripts\flask --app wsgi seed-demo --count 40 --yes
.\.venv\Scripts\flask --app wsgi sync-routing
.\.venv\Scripts\flask --app wsgi run
```

Notes on `build-graph`:
- `scripts/build_graph.py` tries multiple Overpass mirrors automatically (`maps.mail.ru`, `overpass-api.de`, `overpass.private.coffee`) and stores `instance/graph/study_area.graphml`.
- If `study_area.graphml` already exists and you only need to repopulate `road_segments`, run `python scripts/build_graph.py --from-graphml`.
- Run `flask --app wsgi sync-routing` again after any `build-graph`.

---

## OpenCV & YOLO Traffic Congestion Pipeline

Staff (`/staff/traffic/`) can register camera **Viewpoints** (auto-snapped to the nearest mapped `RoadSegment`, with optional pixel-space ROI polygon and counting line JSON), upload recorded video clips (`.mp4`, `.mov`, `.avi`, `.mkv`), and run vehicle detection and congestion estimation:

1. **Frame decoding & ROI masking (`civiceye/traffic/counting.py`):** OpenCV (`cv2.VideoCapture`) samples every `frame_stride` frame (default `6`, ~5 fps on 30 fps clips) and applies an optional ROI polygon mask (`cv2.fillPoly` + `cv2.bitwise_and`).
2. **Detection (`civiceye/traffic/detector.py`):** `YoloDetector` runs Ultralytics `yolov8n` (resolved from `yolov8n.pt` or `weights/yolov8n.pt`) over COCO vehicle classes (`car`, `motorcycle`, `bus`, `truck`).
3. **Tracking & counting (`civiceye/traffic/tracker.py`):** `CentroidTracker` matches detections across frames; `LineCounter` counts line crossings (or unique tracked vehicles per window when no line is set) and calculates **Passenger Car Units (PCU)** (`motorcycle=0.5`, `auto=0.8`, `car=1.0`, `bus=2.5`, `truck=2.5`) and `stopped_ratio`.
4. **Congestion classification (`civiceye/traffic/worker.py`):**
   - `high`: `stopped_ratio >= 0.5` or `pcu_per_min >= 60.0`
   - `medium`: `20.0 < pcu_per_min < 60.0`
   - `low`: `pcu_per_min <= 20.0`
   - Results are saved to `traffic_counts` and `traffic_observations` (`source="video"`), plus an OpenCV-annotated sample frame viewable via `/staff/traffic/jobs/<id>/preview`.
5. **Coverage (`civiceye/services/viewpoint_coverage.py`):** a reading is applied to every segment of the same named road within `TRAFFIC_COVERAGE_M` (default 150 m) of the camera, in both directions (OSM splits roads at every junction, so one short segment would hardly change routes). The camera must be within 40 m of a mapped road.
6. **Timestamps:** readings are dated from the **recording time** entered at upload (IST) plus the window offset, not from processing time.
7. **Routing & map integration:** `cost.py` multiplies travel time on covered roads (`low=1.0`, `medium=1.6`, `high=2.6`) with freshness decay (full weight ≤ 60 min after recording, fading to free-flow by 180 min; older readings are shown faded and ignored). The route planner draws a congestion layer (`/api/segments?observed=1`) and explains avoided congestion, e.g. *"high relative traffic density (camera 'Gate 1', recorded 12 min ago): travel time x2.6"*.

Levels are **relative density for one fixed view**, not verified congestion, and are not comparable between cameras. Thresholds are project defaults, not validated; calibrate them with manual counts (`scripts/eval_counts.py`). No speed is estimated; no face or number-plate recognition.

Uploads are checked with OpenCV: unreadable files, clips over 5 minutes or over 200 MB are rejected.

Measured on this laptop (AMD Ryzen CPU, no GPU, yolov8n, 1280×720): a 20 s clip (100 sampled frames at stride 6) processed in about 6 s; a 20 s job through the web button took about 11 s including model loading. Longer clips scale roughly linearly; use the worker for anything over a minute.

Install: `pip install -r requirements-traffic.txt` (PyTorch CPU, ~1 GB download). Ultralytics and YOLOv8 weights are **AGPL-3.0**.

**Rehearsal without filming:** `python scripts/make_test_clip.py --mode jam --out instance/test_clip_jam.mp4` builds a SYNTHETIC clip (the Ultralytics sample bus photo on a grey background; `--mode flow` moves buses across a count line at `[[640,0],[640,720]]`). Upload it only while signed in as the **demo reviewer**, so its readings are labelled DEMO and appear only with Data = Demo data. For a real pilot, film a short clip from a fixed, safe position.

Run the background worker from the CLI (or click **Run YOLO** per job in `/staff/traffic/`):

```bash
python civiceye/traffic/worker.py --model yolov8n          # poll queue continuously
python civiceye/traffic/worker.py --model yolov8n --once   # process one queued job and exit
```

> **Note:** `--fake` mode (`FakeDetector`) writes `source="fake_test"` observations for development testing only; `/staff/traffic/` never falls back to `FakeDetector` and `fake_test` observations never affect routes.

---

## Other Commands & Verification

```bash
flask --app wsgi create-reviewer     # simulated reviewer account
flask --app wsgi purge-demo --yes    # deletes ONLY records flagged as demo
flask --app wsgi expire-reports      # mark expired road reports
flask --app wsgi eval-routes --trips scripts/test_trips_sample.csv --out route_eval_results.csv

python -m pytest -q                  # run automated test suite
python scripts/browser_smoke.py      # real-browser checkup of the complaint flow (server running)
python scripts/navigate_smoke.py     # real-browser checkup of the route planner (needs demo data)
python scripts/eval_counts.py --manual manual_counts.csv --job <id> --out eval_counts.csv
```

The app loads Bootstrap, Leaflet and Chart.js from public CDNs (with Subresource Integrity hashes), and map tiles from OpenStreetMap. Review the [OSM tile usage policy](https://operations.osmfoundation.org/policies/tiles/) before any public deployment; tile URL and attribution are configurable in `.env`. Road data © OpenStreetMap contributors (ODbL).

---

## Demo

Full script: [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md). In short:

1. **Route planner (`/navigate`)**, Data = *Pilot data*: click A and B on a road near DSCE. The recommended route equals the shortest.
2. In a private window, register a citizen → **Report an issue** → photo, click that road point on the map, category *Pothole*, consent, submit.
3. **Get route** again: unchanged, because unreviewed reports never reroute anyone.
4. As reviewer: open the complaint, confirm category *Pothole*, set risk `5`. The page says **"Route planner: now avoids this road."**
5. **Get route**: a red **P** marker appears and the green route detours; the panel lists the avoided pothole.
6. Resolve the complaint with a note: the original route returns.

---

## Routing Rules

- Only potholes and waterlogging from complaints affect routes, and only after a reviewer sets the category **and** the risk on an open complaint.
- The complaint must be within 25 m of a mapped road. The penalty applies to both directions of a two-way road.
- Penalty by reviewed risk: `1 → 30 s`, `2 → 60 s`, `3 → 120 s`, `4 → 200 s`, `5 → 300 s` (waterlogging × 1.5).
- Several reports on one road count once (the largest). Unverified quick reports count at half weight; reports dismissed by 2+ more users than confirmed are ignored.
- Pothole reports last 30 days, waterlogging 6 hours; saving the review again renews them. Resolving, rejecting or recategorising removes the penalty.
- Video congestion observations multiply segment free-flow time (`1.0×` / `1.6×` / `2.6×`) and fade over 3 hours.
- Times are estimates from assumed road speeds and periodic video observations, not live traffic.

---

## Project Layout

```
civiceye/            Flask application package (app factory in __init__.py)
  blueprints/        public, auth, citizen, staff, media, api, map (route planner), reports, traffic
  services/          workflow, priority, geo, nearby, storage, exports, segments, report_lifecycle,
                     complaint_routing (complaint → road report), routing/ (graph, cost, planner)
  ai/                image.py (replaceable detector interface), text.py (keyword baseline)
  traffic/           detector.py (YoloDetector / FakeDetector), tracker.py, counting.py, worker.py
  templates/, static/
migrations/          Alembic migrations (Flask-Migrate)
scripts/             build_graph.py, browser_smoke.py, navigate_smoke.py, eval_routes.py, eval_counts.py
tests/               pytest suite
docs/                DEMO_GUIDE.md, IMPLEMENTATION_STATUS.md, ARCHITECTURE.md, EVALUATION.md, PRIVACY_SECURITY.md, TEST_REPORT.md
MANUAL_WORK.md       tasks the team must do outside the software
```

## Documentation

- [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md): presentation script and what to say honestly
- [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md): checklist (`COMPLETE` / `PARTIAL` / `NOT STARTED`)
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): architecture, ER diagram, routes, priority definition, status rules
- [docs/EVALUATION.md](docs/EVALUATION.md): how routes, vehicle counts, and SUS usability are evaluated
- [docs/PRIVACY_SECURITY.md](docs/PRIVACY_SECURITY.md): privacy controls, threat notes, retention, backup/restore
- [docs/TEST_REPORT.md](docs/TEST_REPORT.md): what was actually run, and the results
- [MANUAL_WORK.md](MANUAL_WORK.md): approvals, community work, data, models and academic tasks for the team
- `architecture.md`, `plan.md`, `tech_stack.md`: navigation-layer design notes

## Troubleshooting

- `RuntimeError: CIVICEYE_SECRET_KEY is not set`: create `.env` from `.env.example` and set the key.
- `Python was not found`: use `py -3.11` (Windows launcher) or `python3` (macOS/Linux).
- Route planner says `"road graph not loaded"`: run `flask --app wsgi build-graph`, then `flask --app wsgi sync-routing`, then restart `flask run`.
- Traffic job fails or says `"Vehicle detector unavailable"`: run `pip install -r requirements-traffic.txt`; the first run downloads `yolov8n.pt` (keep it in `weights/`).
- A confirmed pothole does not change the route: check the review page says **Affects routing**. If it says it is more than 25 m from a road, the pin is off the road.
- Quick road report warns `"more than 25 m from any mapped road"`: click directly on a road line.
- `ModuleNotFoundError: cv2` when running tests: the traffic-video tests need `opencv-python`; run the rest with `pytest --ignore=tests/test_traffic.py`.
- Map is grey: no internet access, or the tile provider is blocked. Coordinates can still be typed.
- Map tiles say `"Access blocked"`: OpenStreetMap rejects tile requests that carry no `Referer`. The app sends `Referrer-Policy: strict-origin-when-cross-origin` for this reason; do not change it.
- `"Use my location"` does nothing: browsers allow geolocation only on `localhost`/HTTPS and after permission. Click the map instead.
- `400 Bad request` after leaving a form open for hours: the CSRF token expired (4 h). Reload the page.
- Lost the demo passwords: run `flask --app wsgi seed-demo --count 1 --yes` again; it prints new passwords for all demo accounts.
- A phone photo is rejected: the limit is 20 MB per photo (`CIVICEYE_MAX_IMAGE_MB`). Stored copies are downscaled to 2560 px.
- `429 Too many requests`: login (10/min), registration (5/min), complaint submission (10 accepted and 30 attempts per hour), quick reports (10/hour), and video uploads (10/hour) are rate-limited.
