# Recommended Tech Stack

**Principle:** keep what Phase 1 already proves works (Flask + SQLite + Jinja + Leaflet), add only what the synopsis objectives require, and use free/open tools only (budget ₹1,500, no GPU, no paid APIs).

---
## 1. Summary

| Layer | Choice | Status | Why this and not something else |
|---|---|---|---|
| Language | **Python 3.11** | ✅ in repo | PyTorch/OSMnx/OpenCV all support it; 3.14 does not yet support PyTorch well |
| Web framework | **Flask** (app factory + blueprints) | ✅ in repo | Named in the synopsis; small, easy for a student team to read and viva |
| ORM / migrations | **SQLAlchemy + Flask-Migrate (Alembic)** | ✅ in repo | Safe schema evolution across phases |
| Database | **SQLite** in WAL mode | ✅ in repo | Zero-ops; enough for pilot-scale data. Spatial snapping is done in Python, so no PostGIS needed |
| Templating / UI | **Jinja2 + Bootstrap 5 + vanilla JS** | ✅ in repo | Mobile-first, no build step; React would add tooling cost with no objective gain |
| Map | **Leaflet** + OpenStreetMap tiles | ✅ in repo | Free, light, mobile-friendly |
| Charts | **Chart.js** | ✅ in repo | Already used on dashboard |
| Auth / security | Flask-Login, Flask-WTF (CSRF), Flask-Limiter, Werkzeug password hashing | ✅ in repo | Already tested |
| Road network | **OSMnx** (download/simplify) + **OpenStreetMap** | ➕ add | One call builds a drivable graph with lengths and speed tags |
| Graph / routing | **NetworkX** (`dijkstra_path`, `shortest_simple_paths`) | ➕ add | Matches Objective 3; correct for non-negative costs; k-alternatives built in |
| Geometry | **Shapely 2 (STRtree)** + **pyproj** | ➕ add | Snap a point to the nearest segment, fast and exact |
| Vehicle detection | **YOLO "nano" model via Ultralytics** on **PyTorch (CPU)** | ➕ add | Pretrained COCO car/motorcycle/bus/truck classes; runs on a laptop at ~5 fps sampling |
| Tracking | Ultralytics built-in **ByteTrack** (or simple centroid tracker as fallback) | ➕ add | Avoids double-counting; yields stopped-vehicle signal |
| Video processing | **OpenCV (`opencv-python-headless`)** | ➕ add | Frame decode, ROI mask, line drawing |
| Background jobs | **DB-backed queue + one worker process** (`python -m civiceye.traffic.worker`) | ➕ add | No Redis/Celery. Survives restarts because job state is in SQLite |
| Data analysis | **pandas**, **numpy**, optional **matplotlib** for report figures | ➕ add | Evaluation tables, MAE/MAPE |
| Testing | **pytest** (+ existing real-browser smoke script) | ✅ in repo | 73 tests already |
| Version control | **Git + GitHub** (feature branches, PR review) | ✅ | Required by synopsis |
| Docs | Markdown in repo + Google Docs/Canva for report/poster | ✅ | Per synopsis |
| Surveys | **Google Forms** (+ pandas for analysis) | ✅ | Per synopsis |

---
## 2. Detector decision (the one choice worth discussing)

| Option | Pros | Cons | Recommendation |
|---|---|---|---|
| **Ultralytics YOLOv8n / YOLO11n** | Easiest API, built-in tracking, pretrained, fast on CPU | **AGPL-3.0** licence | ✅ **Use for the academic pilot**; keep repo public; mention licence in report |
| YOLOX-s / YOLOv7 (Apache/GPL variants) | More permissive (YOLOX: Apache-2.0) | More setup, tracking must be added | Fallback if the project is ever deployed publicly |
| torchvision Faster R-CNN / SSD-Lite | BSD licence, in PyTorch | Slower on CPU | Backup |
| Fine-tune on local clips | Better on autos / two-wheelers | Needs annotation time (manual work) | Only if baseline counting error is too high |

Behind the `VehicleDetector` interface, swapping any of these is a one-file change.

**Auto-rickshaws:** COCO has no "auto" class. Initial approach = map them to `car` weight 0.8 via a documented rule; improvement = small fine-tune using ~200 locally annotated frames (optional).

---
## 3. Dependency files

### `requirements.txt` (runtime, new lines marked ➕)

```
Flask
Flask-SQLAlchemy
Flask-Migrate
Flask-Login
Flask-WTF
Flask-Limiter
python-dotenv
Pillow
➕ osmnx
➕ networkx
➕ shapely>=2
➕ pyproj
➕ numpy
➕ pandas
➕ opencv-python-headless
➕ ultralytics        # pulls torch; install CPU wheel
```

### `requirements-dev.txt`

```
-r requirements.txt
pytest
pytest-cov
```

Install order tip (Windows): install the CPU build of PyTorch first (`pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu`), then `pip install ultralytics`.

To keep the web app lightweight for people who only work on the UI: put the heavy CV packages in `requirements-cv.txt` and have the app **degrade gracefully** (the traffic page says "worker not installed") — the same pattern used for "AI unavailable" in Phase 1.

---
## 4. Frontend notes

| Topic | Decision |
|---|---|
| Layout | Bootstrap 5 grid, mobile-first; bottom-sheet style panel on phones for route results |
| Map | Leaflet; segments drawn as polylines coloured **and** patterned/labelled (low = solid thin, medium = dashed, high = thick) so it is not colour-only |
| Libraries | Vendor Bootstrap/Leaflet/Chart.js into `static/vendor/` so the demo works with poor Wi-Fi (map tiles still need internet; add a "tiles unavailable" message) |
| Accessibility | Labels on all inputs, keyboard-reachable map controls, text alternative list of routes, contrast check |
| Geolocation | Used only after user permission; manual pin always available |
| Safety text | "Do not use while riding or driving" shown on the navigate page |

---
## 5. Hosting and running (budget-aware)

| Scenario | Setup | Cost |
|---|---|---|
| Development | `flask run` + worker in second terminal | ₹0 |
| Demo / viva | College laptop, hotspot for tiles | ₹0 |
| Awareness session | Same laptop on LAN, phones open `http://<laptop-ip>:5000` (HTTPS is required for geolocation off-localhost → use manual pin, or a free tunnel such as Cloudflare Tunnel / ngrok free tier) | ₹0 |
| Optional public pilot | Free tier (Render / PythonAnywhere) for the **web only**; video worker stays on a laptop | ₹0 — needs guide approval, HTTPS, backups, OSM tile-policy review |

Production-style server if needed: `waitress` (Windows) or `gunicorn` (Linux), single worker, SQLite WAL.

---
## 6. What we are deliberately *not* using

| Not used | Reason |
|---|---|
| React / Vue SPA | No objective needs it; adds build chain and onboarding cost |
| PostgreSQL + PostGIS | Overkill for ~1–2 km area; adds ops. Revisit only for city-scale |
| Celery + Redis / RabbitMQ | A single worker polling SQLite is enough |
| Google Maps / Mapbox APIs | Paid / restricted, and the project's point is an independently configurable stack |
| Live traffic APIs | Optional only; core must run without them (synopsis) |
| Face / number-plate recognition | Out of scope and a privacy risk |
| Docker | Nice to have later; not needed for the pilot |
| A trained text classifier | Needs a real labelled dataset; keyword baseline stays honestly labelled |

---
## 7. Version pinning policy

- Pin exact versions in `requirements.lock` after the first full successful install.
- Record Python, OS, CPU and `ultralytics`/`torch` versions in `docs/TEST_REPORT.md` next to every benchmark so results are reproducible.
- Record model weight file name + SHA-256 in the model card.