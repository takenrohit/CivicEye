# Implementation status

Legend: **COMPLETE** · **PARTIAL** · **BLOCKED** · **NOT STARTED**.

## Phase plan

| Phase | Scope | State |
|---|---|---|
| 1. Base | App factory, auth/roles, complaint workflow, review, priority, nearby lookup, map, dashboard, CSV, demo seed, tests, docs | COMPLETE |
| 2. Road network + reports + duplicate linking | OSMnx road graph (`scripts/build_graph.py`), `road_segments`, expiring `road_reports` + confirm/dismiss + escalation, public Leaflet map (`/map`), segment snapping, `ReportGroup` / `ReportLink` duplicate linking APIs | COMPLETE |
| 3. Traffic video (YOLO + OpenCV) | Viewpoints, video upload, DB job queue + worker (`civiceye/traffic/worker.py`), `YoloDetector` (`yolov8n`) + `FakeDetector`, `CentroidTracker`, `LineCounter`, `CountingPipeline`, `/staff/traffic/` UI, `scripts/eval_counts.py` | COMPLETE (requires local video clips + manual count CSV for O2 evaluation) |
| 4. Routing engine + navigation UI | Edge cost model (`cost.py`), Dijkstra + k alternatives + distance-only baseline (`planner.py`), `/api/route` with GeoJSON geometry & bounds, `/navigate` UI, `scripts/eval_routes.py` | COMPLETE (requires field test-trip times for O3 evaluation) |
| 5. Community work + hardening | `scripts/eval_sus.py`, CSP/security headers; real-world survey (30–50), awareness session + demo, usability testing (≥15 SUS), and real-phone testing remain manual team tasks | PARTIAL (see `MANUAL_WORK.md`) |
| *Optional* | Trained pothole/litter image model (`civiceye/ai/image.py`), text TF-IDF model (`civiceye/ai/text.py`), email/SMS alerts | NOT STARTED (uses honest "AI unavailable" and keyword-rule baseline) |

## Detailed checklist

| Requirement | State | Notes |
|---|---|---|
| Flask app factory, config from env, SQLite, Flask-Migrate | COMPLETE | `civiceye/__init__.py`, `migrations/` |
| Register / login / logout, hashed passwords, rate limits | COMPLETE | |
| Roles: citizen, reviewer, admin; secure `create-admin` command | COMPLETE | Reviewers labelled simulated |
| Public pages: home, guidance/limitations, privacy/consent, aggregate stats, `/map`, `/navigate` | COMPLETE | |
| Complaint form: required image, extras (limit 3), description length, observation time, geolocation after permission, manual map pin, editable coordinates, landmark, category, consent | COMPLETE | Browser behaviour not tested on a real phone |
| "AI unavailable" display, no blocking on AI failure | COMPLETE | |
| Original automated output stored separately from human categories | COMPLETE | `inference_records` vs `submitted_category` / `reviewed_category` |
| Nearby existing reports before submission (no personal data) | COMPLETE | |
| Opaque complaint ID, transactional save, confirmation page, history event, staff visibility | COMPLETE | Files are removed if the DB transaction fails |
| Complaint detail with history, priority breakdown, resolution verification notice | COMPLETE | |
| Citizen category correction, clarification/evidence, reopening request | COMPLETE | |
| In-app notifications | COMPLETE | Email/SMS: NOT STARTED (disabled) |
| Feedback | COMPLETE | |
| Status transitions enforced in backend, mandatory reject reason and resolution note | COMPLETE | |
| Public vs internal notes | COMPLETE | |
| Assignment to (simulated) departments and reviewers | COMPLETE | |
| Category/risk/assignment/override changes recorded | COMPLETE | |
| Priority engine with provisional state, caps, override | COMPLETE | C is 0 until phase 2 linking |
| Reviewer dashboard: totals, category/status charts, unreviewed and high-priority queues, resolution summary | COMPLETE | |
| Filters: date, category, status, department, priority band, landmark, demo/real | COMPLETE | Location filter is landmark text only |
| Staff map with markers (shape + letter, not colour only) | COMPLETE | |
| Public road map (`/map`) + instant road reports (`/reports`, `/api/reports`) with expiry, confirm/dismiss, escalation, segment snapping | COMPLETE | |
| Duplicate linking / incident groups API (`/api/reports/groups`, `/link`, `/unlink`) | COMPLETE | |
| Traffic-video YOLO detection, tracking, counting, DB worker, `/staff/traffic/` UI | COMPLETE | Tested with `yolov8n.pt` + synthetic video |
| Congestion-aware Dijkstra routing (`/api/route`, `/navigate`) with k alternatives, distance baseline, explanations | COMPLETE | Tested with synthetic & OSM graphs |
| Safe, authorised CSV export | COMPLETE | |
| Admin: reviewers, departments + category mapping, feedback, audit log | COMPLETE | |
| Demo seed / purge commands, DEMO labels in UI and CSV | COMPLETE | |
| Upload validation, EXIF removal, random names, authorised media route, path-traversal guard | COMPLETE | Phone photos up to 20 MB; stored copy downscaled to 2560 px |
| Image AI module interface (pothole/litter) | PARTIAL | Interface + honest unavailable backend only (optional stretch) |
| Text TF-IDF + logistic regression | NOT STARTED | Needs a genuine labelled dataset; keyword baseline used |
| Community survey (30–50), awareness session, usability testing (≥15 SUS) | NOT STARTED | Manual team work — see `MANUAL_WORK.md`; `scripts/eval_sus.py` ready to score SUS CSV |
| README, architecture + ER diagram, routes, privacy notes, test report | COMPLETE | |
| MANUAL_WORK.md | COMPLETE | |
