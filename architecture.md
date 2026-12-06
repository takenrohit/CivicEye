# Target Architecture (Phase 1 + Navigation Layer)
This extends the existing CivicEye Flask architecture. Phase 1 modules stay untouched; new modules are added beside them and talk through small interfaces.

---
## 1. System context

```
                     ┌────────────────────────────────────────────────┐
                     │                    BROWSER                     │
                     │  Jinja pages + Bootstrap 5 + vanilla JS        │
                     │  Leaflet (map)   Chart.js (charts)             │
                     └───────────────┬────────────────────────────────┘
                                     │  HTTPS / session cookie + CSRF
 ┌───────────────────────────────────▼──────────────────────────────────────────┐
 │                         FLASK APP  (civiceye/)                               │
 │                                                                              │
 │  Blueprints:  public · auth · citizen · staff · media · api                  │
 │               ── NEW ──  map · reports · navigate · traffic                 │
 │                                                                              │
 │  Services:    workflow · priority · geo · nearby · storage · exports         │
 │               ── NEW ──  segments · report_lifecycle · congestion ·          │
 │                          routing (cost, dijkstra, explain) · freshness       │
 │                                                                              │
 │  Adapters:    ai/image.py (ImageDetector)    ai/text.py (keyword rule)       │
 │               ── NEW ──  traffic/detector.py (VehicleDetector)               │
 └───────┬──────────────────────┬─────────▼──────────┐         ┌────────────────┘
         │                      │                              │
 ┌───────▼────────┐   ┌─────────▼──────────┐         ┌─────────▼──────────────┐
 │ SQLite (WAL)   │   │ instance/uploads/  │         │ instance/graph/        │
 │ SQLAlchemy +   │   │ images, video clips│         │ study_area.graphml     │
 │ Alembic        │   │ (random names,     │         │ (built offline by      │
 │                │   │  outside static/)  │         │  scripts/build_graph)  │
 └───────▲────────┘   └─────────▲──────────┘         └─────────▲──────────────┘
         │                      │                              │
 ┌───────┴──────────────────────┴──────────────────────────────┴────────────────┐
 │                    TRAFFIC WORKER  (separate process)                        │
 │  polls `traffic_jobs` → OpenCV decode → YOLO detect → tracker → counting     │
 │  line/ROI → writes `traffic_counts` + `traffic_observations`                 │
 └──────────────────────────────────────────────────────────────────────────────┘
Browser ··tiles··> OpenStreetMap          CLI: flask create-admin / seed-demo / build-graph / recompute-congestion
```

**Why this shape**
- **One Flask process, one SQLite file, one worker.** No Redis, Celery, Docker or cloud — fits a ₹1,500 budget and a college laptop demo.
- **Heavy work (video) is out of the request cycle**: the web process only inserts a `traffic_jobs` row.
- **The road graph is loaded once into memory** at app start (a few thousand edges for 1–2 km); routing runs in milliseconds.
- **Routes never call a model directly.** They read stored observations and reports. That keeps routing deterministic and testable.

---
## 2. Module map (new code)

```
civiceye/
  blueprints/
    map.py          GET /map                    public map page (reports + congestion)
    reports.py      GET/POST /reports...        road-condition reports
    navigate.py     GET /navigate               route UI
    traffic.py      /staff/traffic/...          upload clips, ROI, jobs, results
    api.py          + /api/segments /api/reports /api/route /api/congestion
  services/
    segments.py     snap lat/lon → nearest segment (STRtree / KD-tree)
    report_lifecycle.py  active/expired/cleared, TTL per type, reconfirm
    congestion.py   counts → PCU → low/med/high, freshness decay
    freshness.py    "observed N min ago", stale rules
    routing/
      graph.py      load GraphML, attach segment ids, cache
      cost.py       edge cost function (the transparent model)
      planner.py    Dijkstra + k alternatives + baseline
      explain.py    human-readable "why this route"
  traffic/
    detector.py     VehicleDetector interface + YoloDetector
    tracker.py      ByteTrack/centroid tracker wrapper
    counting.py     ROI, line crossing, per-class and PCU counts
    worker.py       job loop (python -m civiceye.traffic.worker)
scripts/
  build_graph.py    OSMnx download → simplify → GraphML + segment rows
  eval_counts.py    automated vs manual counts → MAE / MAPE CSV
  eval_routes.py    estimated vs measured trip times
```

---
## 3. Data model additions

Existing tables are unchanged: `users, departments, category_departments, complaints, attachments, inference_records, status_events, assignments, reopen_requests, notifications, feedback, audit_events`.

```mermaid
erDiagram
  road_segments ||--o{ road_reports : "affects"
  road_segments ||--o{ traffic_observations : "has"
  viewpoints ||--o{ traffic_uploads : "recorded at"
  viewpoints }o--|| road_segments : "covers"
  traffic_uploads ||--o{ traffic_jobs : "processed by"
  traffic_jobs ||--o{ traffic_counts : "produces"
  traffic_counts ||--o| traffic_observations : "summarised into"
  road_reports ||--o{ report_confirmations : "confirmed by"
  users ||--o{ road_reports : "submits"
  road_reports }o--o| complaints : "escalated to"
  road_segments {
    int id PK
    bigint osm_way_id
    bigint u_node
    bigint v_node
    string name
    string highway
    float length_m
    float free_flow_kmph
    text geometry_geojson
    bool oneway
  }
  road_reports {
    int id PK
    string public_id UK
    int reporter_id FK
    int segment_id FK
    string type "heavy_traffic|blocked_lane|full_block|waterlogging|pothole|road_work"
    float latitude
    float longitude
    text description
    datetime created_at
    datetime expires_at
    string status "active|expired|cleared"
    int confirm_count
    int dismiss_count
    bool is_demo
    int complaint_id FK "optional escalation"
  }
  report_confirmations {
    int id PK
    int report_id FK
    int user_id FK
    string vote "confirm|dismiss"
    datetime at
  }
  viewpoints {
    int id PK
    string name
    int segment_id FK
    float latitude
    float longitude
    text roi_polygon_json
    text count_line_json
    string direction_label
  }
  traffic_uploads {
    int id PK
    int viewpoint_id FK
    string stored_name
    datetime recorded_at
    string period "peak|offpeak"
    float duration_s
    int uploaded_by FK
  }
  traffic_jobs {
    int id PK
    int upload_id FK
    string status "queued|running|done|failed"
    string model_name
    float conf_threshold
    int frame_stride
    datetime started_at
    datetime finished_at
    text error
  }
  traffic_counts {
    int id PK
    int job_id FK
    float window_start_s
    float window_len_s
    json per_class
    float pcu
    float stopped_ratio
  }
  traffic_observations {
    int id PK
    int segment_id FK
    datetime observed_at
    string period
    float pcu_per_min
    float stopped_ratio
    string level "low|medium|high"
    string source "video|manual|demo"
    int job_id FK
    string threshold_version
  }
  congestion_thresholds {
    int id PK
    string version
    float low_max
    float high_min
    float stopped_high
    text rationale
  }
```

**Notes**
- `road_reports` is **separate from `complaints`**: citizens see road reports immediately (synopsis O4), while complaints go through the reviewer workflow. A pothole report can be *escalated* to a complaint (one click) so the Phase 1 workflow is reused instead of duplicated.
- `traffic_observations` rows are **append-only history**; routing reads the latest relevant row per segment (or the time-of-day profile).
- All timestamps UTC in DB, shown in Asia/Kolkata.
- Videos may be deleted after counting (setting `CIVICEYE_KEEP_VIDEOS=0`); only aggregates are retained → privacy by default.

---
## 4. Key interfaces (so teams can work in parallel)

```python
# traffic/detector.py
class VehicleDetector(Protocol):
    def detect(self, frame: np.ndarray) -> list[Detection]: ...
# Detection = (x1, y1, x2, y2, cls: Literal["car","motorcycle","bus","truck","auto"], conf: float)
# services/congestion.py
def classify(pcu_per_min: float, stopped_ratio: float, th: Thresholds) -> Level: ...
# services/routing/cost.py
def edge_cost(seg: Segment, ctx: RoutingContext) -> EdgeCost | None   # None = blocked/unavailable
# services/routing/planner.py
def plan(origin: LatLon, dest: LatLon, ctx: RoutingContext, k: int = 3) -> list[Route]
```

Fake implementations (`FakeDetector`, `DemoObservations`) let Frontend and Routing proceed before real videos exist.

---
## 5. Routing engine design

### Graph
- `ox.graph_from_point(DSCE_centre, dist≈1500, network_type="drive")` → simplify → project → save GraphML.
- Each edge gets `segment_id`, `length_m`, `free_flow_kmph` (from `maxspeed` tag, else defaults per `highway` class, e.g. residential 20, tertiary 25, secondary 30).
- Two-wheelers and pedestrians: v1 uses `drive` network. A `bike`/`walk` network is a documented stretch goal.

### Edge cost (all non-negative → Dijkstra is valid)
```
t0      = length_m / (free_flow_kmph / 3.6)                      # seconds
cong    = multiplier[level]  × freshness_weight                  # level from latest observation
inc     = Σ penalty_seconds[type] × age_decay  (active reports on this segment)
cost    = t0 × cong  +  inc
cost    = ∞ / edge removed   if a confirmed full_block report is active
```

| Parameter | Initial value | How it gets set |
|---|---|---|
| multiplier low / medium / high | 1.0 / 1.6 / 2.6 | tuned on test trips; stored in `config.py` and shown in the UI help |
| penalty: heavy_traffic | +45 s | configurable |
| penalty: blocked_lane | +90 s | configurable |
| penalty: waterlogging | +120 s | configurable |
| penalty: road_work | +60 s | configurable |
| penalty: pothole | +15 s | configurable |
| full_block | edge removed | needs ≥ 2 confirmations, or reviewer confirmation |
| freshness_weight | 1.0 within 60 min of observation → fades linearly to 0 (= "no data", multiplier 1.0) at 3 h; peak/off-peak profile is used when matching period exists | tunable |

### Alternatives
1. Run Dijkstra → route A (recommended).
2. Run `networkx.shortest_simple_paths` (Yen) on the cost graph for up to k=3 distinct routes, discarding near-duplicates (> 80 % shared edges).
3. Always also compute the **distance-only baseline** (cost = length) to show "what a naive route would do" — this is the comparison required in the evaluation.

### Explanation generator
Compare edges in recommended vs baseline. For each baseline edge not in the recommended route, emit the reason it was penalised:

> "Avoids **Kanakapura Rd (segment 41)**: high congestion observed 12 min ago (video). Adds 220 m but saves an estimated 3 min vs the shortest route."

Rules: cite **source** (video / community report), **age**, and **cost delta**. If no penalty applied → "Shortest route; no congestion or reports affect this area."

---
## 6. Vehicle-counting pipeline

```
clip.mp4 ─► OpenCV VideoCapture (stride = every Nth frame, default 5 fps)
         ─► ROI mask (polygon from viewpoint config)
         ─► YOLO nano: classes {car, motorcycle, bus, truck}  (auto-rickshaw ≈ "car" or custom mapped; documented)
         ─► tracker (ByteTrack) → track ids (anonymous, never stored beyond job)
         ─► counting line crossing → per-class counts per 60 s window
         ─► PCU = 0.5·two-wheeler + 1.0·car + 0.8·auto + 2.5·bus/truck
         ─► stopped_ratio = fraction of tracks with displacement < ε over window
         ─► classify(pcu_per_min, stopped_ratio) → low / medium / high
         ─► INSERT traffic_counts, traffic_observations
```

- Privacy: no face/plate recognition; frames not saved; tracks are in-memory ints.
- **Threshold calibration:** after the first batch of clips, choose `low_max` / `high_min` from the 33rd/66th percentiles of PCU/min across peak + off-peak clips *per viewpoint class* (e.g. arterial vs lane), record in `congestion_thresholds.rationale`. A rule `stopped_ratio > 0.5 → high` overrides low-count jams.
- **Evaluation:** `eval_counts.py` compares automated to manual counts per window → MAE, MAPE, per-class confusion, bias; saved as CSV for the report.

---
## 7. Report lifecycle

```
          submit                               time passes / votes
 (none) ───────► ACTIVE ───────────────────────────────────────► EXPIRED
                  │  ▲                                              ▲
                  │  └── reconfirm (+TTL, up to cap) ───────────────┘
                  └──── dismiss votes ≥ 3 or reviewer clear ─► CLEARED
```

| Type | Default TTL | Reconfirm extends by |
|---|---|---|
| heavy_traffic | 45 min | 30 min |
| blocked_lane | 3 h | 2 h |
| full_block | 2 h | 1 h |
| waterlogging | 6 h | 3 h |
| road_work | 7 d | 7 d |
| pothole | 30 d | 30 d |

Expiry is **computed on read** (`status = active AND expires_at > now`) — no scheduler needed, consistent with how priority age is computed in Phase 1. A nightly `flask expire-reports` command only tidies stored `status`.

---
## 8. API surface (new)

| Route | Method | Access | Purpose |
|---|---|---|---|
| `/map` | GET | public | map page |
| `/api/segments` | GET | public | GeoJSON of segments + latest level + `observed_at` |
| `/api/reports?bbox=` | GET | public | active reports (type, coarse location, age; **no reporter identity**) |
| `/api/reports` | POST | login + CSRF | create report; snaps to segment; rate-limited (e.g. 10/h) |
| `/api/reports/<id>/vote` | POST | login | confirm / dismiss |
| `/api/reports/<id>/escalate` | POST | login | create a Phase 1 complaint from a pothole/waterlogging report |
| `/api/route?from=&to=&k=3` | GET | public | routes, costs, explanation, baseline |
| `/navigate` | GET | public | route UI |
| `/staff/traffic/` | GET/POST | staff | viewpoints, uploads, jobs, results, CSV |
| `/staff/traffic/jobs/<id>` | GET | staff | per-window counts and chart |
| `/staff/reports` | GET/POST | staff | clear / confirm reports |

Public endpoints return **aggregated or coarse** data only. Exact reporter identity is never exposed.

---
## 9. Security, privacy and operations (inherits Phase 1)

- Session cookie + CSRF on every POST; Flask-Limiter for login, registration, report and route calls.
- Uploads: type/size validation, random filenames, outside `static/`, authorised media route.
- CSP header added in hardening phase (Leaflet/Chart.js/Bootstrap CDNs allow-listed with SRI, or vendored locally to make demos work offline).
- Referrer-Policy stays `strict-origin-when-cross-origin` (OSM tile requirement).
- Retention: videos deleted after job success unless admin keeps; observations/aggregates kept.
- Backups: copy `instance/civiceye.sqlite3` + `instance/uploads/`.
- `is_demo` flag on every new table that holds user-facing data; `purge-demo` extended.

---
## 10. Testing strategy

| Layer | What | Tool |
|---|---|---|
| Unit | cost function, thresholds, TTL/expiry, snapping, explanation text | pytest |
| Property | edge costs never negative; blocked edge never in route | pytest + hypothesis (optional) |
| Integration | report → appears in `/api/reports` → route changes | Flask test client |
| Vision | known 30 s clip with hand-counted ground truth → counts within tolerance | pytest marked `slow` |
| Browser | map loads, report submit, navigate flow | existing `browser_smoke.py` extended |
| Field | ≥ 10 test trips, real phones | manual log in `docs/TEST_REPORT.md` |