# CivicEye
An AI-Based Traffic, Pothole and Civic Complaint Analysis System

DSCE Information Science and Engineering community project, academic year 2026–27.
Study area: about 1.5 km around DSCE, Kumaraswamy Layout, Bengaluru (pilot permissions not yet obtained).
Primary SDG alignment: SDG 11, Sustainable Cities and Communities.

> **Academic decision-support prototype.** Not an official government complaint portal, navigation
> service, emergency service or traffic-control system, and it does not guarantee civic repairs.
> Reviewer/"officer" accounts are simulated project roles.

## What it does

Citizens report potholes and other civic issues with a photo and location. A project reviewer
confirms each report. Confirmed potholes and waterlogging are attached to the road they are on, and
the **route planner** then recommends routes from A to B that avoid those roads.

```
citizen photo + location → reviewer confirms category and risk → road report on the nearest road
→ Dijkstra route planner adds a penalty to that road → recommended route avoids it
→ complaint resolved → penalty removed, normal route returns
```

| Feature | Kind | State |
|---|---|---|
| Accounts, roles, complaint submission with photos, tracking, review workflow, notifications, reopening, feedback | Operational | Working |
| Route planner (`/navigate`): recommended route, alternatives and shortest-distance route, with the reasons | Dijkstra on OpenStreetMap roads (not AI) | Working |
| Confirmed potholes/waterlogging change routes (penalty 30–300 s by reviewed risk 1–5) | Rule-based | Working |
| Quick road reports without a photo (traffic, blocked lane, etc.), confirm/dismiss votes, auto-expiry | Rule-based | Working |
| Public road map with active reports, refreshes every 30 s | Operational | Working |
| Category suggestion from the description | **Keyword rule** (not AI, not evaluated) | Working |
| Priority score `P = 0.45R + 0.25L + 0.20A + 0.10C` | Rule-based, human-reviewed inputs | Working |
| **Pothole detection from photos / camera feed** | Trained AI | **Not built yet.** The app shows "AI unavailable" and a reviewer decides |
| Traffic-video vehicle counting (YOLO) feeding congestion | Pretrained detector | Code present; needs `opencv-python` and `ultralytics` installed |
| Demo data | Synthetic, labelled DEMO everywhere | `seed-demo` command |

How a complaint photo is checked and used for routing is explained in
[docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Setup (Windows PowerShell, tested)

Requires Python 3.11 (tested with 3.11.9) and internet access for the road download and map tiles.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
# put a random value in .env:
.\.venv\Scripts\python -c "import secrets; print(secrets.token_hex(32))"
#   CIVICEYE_SECRET_KEY=<paste>

.\.venv\Scripts\flask --app wsgi db upgrade          # create / migrate the SQLite database
.\.venv\Scripts\flask --app wsgi init-departments    # simulated departments + category mapping
.\.venv\Scripts\flask --app wsgi build-graph         # download ~1.5 km of roads around DSCE (OpenStreetMap)
.\.venv\Scripts\flask --app wsgi create-admin        # prompts for email and hidden password
.\.venv\Scripts\flask --app wsgi seed-demo --count 40 --yes   # optional synthetic DEMO data; prints demo passwords
.\.venv\Scripts\flask --app wsgi sync-routing        # link confirmed complaints to roads
.\.venv\Scripts\flask --app wsgi run                 # http://127.0.0.1:5000
```

On Linux/macOS use `python3.11 -m venv .venv`, `source .venv/bin/activate`, then the same `flask --app wsgi ...` commands.

`build-graph` tries several Overpass servers; if all fail, wait a few minutes and run it again.
Run `sync-routing` again after any `build-graph`.

Other commands:

```powershell
.\.venv\Scripts\flask --app wsgi create-reviewer     # simulated reviewer account
.\.venv\Scripts\flask --app wsgi purge-demo --yes    # deletes ONLY records flagged as demo
.\.venv\Scripts\flask --app wsgi expire-reports      # mark expired road reports
.\.venv\Scripts\python -m pytest -q                  # run tests
.\.venv\Scripts\python scripts\browser_smoke.py      # real-browser checkup of the complaint flow (server running, installed Edge)
.\.venv\Scripts\python scripts\navigate_smoke.py     # real-browser checkup of the route planner (needs demo data)
```

Traffic video (optional): install `opencv-python` and `ultralytics` (downloads YOLO weights; check the
licence before use), then run the worker with `.\.venv\Scripts\python civiceye\traffic\worker.py`.
`--fake` runs are tagged as test data and never affect routes.

The app loads Bootstrap, Leaflet and Chart.js from public CDNs (with Subresource Integrity hashes), and map tiles from OpenStreetMap. Review the [OSM tile usage policy](https://operations.osmfoundation.org/policies/tiles/) before any public deployment; the tile URL and attribution are configurable in `.env`. Road data © OpenStreetMap contributors (ODbL).

## Demo

Full script: [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md). In short:

1. **Route planner**, Data = Pilot data: click A and B on a road near DSCE. The recommended route equals the shortest.
2. In a private window, register a citizen → **Report an issue** → photo, click that road point on the map, category Pothole, consent, submit.
3. **Get route** again: unchanged, because unreviewed reports never reroute anyone.
4. As reviewer: open the complaint, confirm category Pothole, set risk 5. The page says **"Route planner: now avoids this road."**
5. **Get route**: a red **P** marker appears and the green route detours; the panel lists the avoided pothole.
6. Resolve the complaint with a note: the original route returns.

Use **Report an issue** (photo, reviewed, full weight) for the main demo. **Quick road report** has no
photo and counts at half weight until another user confirms it.

## Routing rules

- Only potholes and waterlogging from complaints affect routes, and only after a reviewer sets the category **and** the risk on an open complaint.
- The complaint must be within 25 m of a mapped road. The penalty applies to both directions of a two-way road.
- Penalty by reviewed risk: 1 → 30 s, 2 → 60 s, 3 → 120 s, 4 → 200 s, 5 → 300 s (waterlogging × 1.5).
- Several reports on one road count once (the largest). Unverified quick reports count at half weight; reports dismissed by 2+ more users than confirmed are ignored.
- Pothole reports last 30 days, waterlogging 6 hours; saving the review again renews them. Resolving, rejecting or recategorising removes the penalty.
- Times are estimates from assumed road speeds, not live traffic. Penalty values are design choices, not validated.

## Project layout

```
civiceye/            Flask application package (app factory in __init__.py)
  blueprints/        public, auth, citizen, staff, media, api, map (route planner), reports, traffic
  services/          workflow, priority, geo, nearby, storage, exports, segments, report_lifecycle,
                     complaint_routing (complaint → road report), routing/ (graph, cost, planner)
  ai/                image.py (replaceable detector interface), text.py (keyword baseline)
  traffic/           vehicle detector, tracker, counting pipeline, worker
  templates/, static/
migrations/          Alembic migrations (Flask-Migrate)
scripts/             build_graph.py, browser checks, route and count evaluation
tests/               pytest suite
docs/                demo guide, status checklist, architecture, privacy notes, test report, evaluation
MANUAL_WORK.md       tasks the team must do outside the software
```

## Documentation

- [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md): presentation script and what to say honestly
- [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md): checklist (COMPLETE / PARTIAL / NOT STARTED)
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): architecture, ER diagram, routes, priority definition, status rules
- [docs/EVALUATION.md](docs/EVALUATION.md): how routes and counts are evaluated
- [docs/PRIVACY_SECURITY.md](docs/PRIVACY_SECURITY.md): privacy controls, threat notes, retention, backup/restore
- [docs/TEST_REPORT.md](docs/TEST_REPORT.md): what was actually run, and the results
- [MANUAL_WORK.md](MANUAL_WORK.md): approvals, community work, data, models and academic tasks for the team
- `architecture.md`, `plan.md`, `tech_stack.md`: navigation-layer design notes

## Troubleshooting

- `RuntimeError: CIVICEYE_SECRET_KEY is not set`: create `.env` from `.env.example` and set the key.
- `Python was not found`: use `py -3.11` (Windows launcher) or install Python 3.11.
- Route planner says "road graph not loaded": run `flask --app wsgi build-graph`, then `sync-routing`, then restart `flask run`.
- A confirmed pothole does not change the route: check the review page says **Affects routing**. If it says it is more than 25 m from a road, the pin is off the road. If it does, the road may have no nearby alternative; try risk 5 or other A/B points.
- Quick road report warns "more than 25 m from any mapped road": click exactly on a road line.
- `ModuleNotFoundError: cv2` when running tests: the traffic-video tests need `opencv-python`; run the rest with `pytest --ignore=tests/test_traffic.py`.
- Map is grey: no internet access, or the tile provider is blocked. Coordinates can still be typed.
- Map tiles say "Access blocked": OpenStreetMap rejects tile requests that carry no `Referer`. The app sends `Referrer-Policy: strict-origin-when-cross-origin` for this reason; do not change it. Browser extensions that strip referrers cause the same problem; try a private window.
- "Use my location" does nothing: browsers allow geolocation only on `localhost`/HTTPS and after permission. Click the map instead.
- `400 Bad request` after leaving a form open for hours: the CSRF token expired (4 h). Reload the page.
- Lost the demo passwords: run `seed-demo --count 1 --yes` again; it prints new passwords for all demo accounts.
- A phone photo is rejected: the limit is 20 MB per photo (`CIVICEYE_MAX_IMAGE_MB`). Stored copies are downscaled to 2560 px.
- `429 Too many requests`: login (10/min), registration (5/min), complaint submission (10 accepted and 30 attempts per hour) and quick reports (10/hour) are rate-limited.
