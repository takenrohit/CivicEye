# CivicEye / Smart Traffic Navigation System — Project Plan
DSCE, Dept. of ISE · AY 2026-27 · Community project · Pilot area: ~1–2 km around DSCE, Kumaraswamy Layout, Bengaluru
Primary SDG: 11 (targets 11.2, 11.3, 11.6) · Secondary: SDG 9

> **Nature of the project:** a limited academic prototype. It complements Google Maps, Waze and Bengaluru Traffic Police tools; it does not replace or outperform them. It makes **no** guarantee of time savings, repairs or real-time accuracy.

---

## 1. Where we are today (audit of `takenrohit/CivicEye`)

| Area | State | Evidence |
|---|---|---|
| Flask app factory, SQLite, Alembic migrations, CLI | ✅ Done | `civiceye/`, `migrations/` |
| Accounts + roles (citizen / reviewer / admin), rate-limits, CSRF | ✅ Done | Phase 1 |
| Civic complaint workflow (submit → review → assign → resolve → reopen), notifications, feedback | ✅ Done | 73 pytest tests, 36-check browser script |
| Priority score `P = 0.45R + 0.25L + 0.20A + 0.10C` | ✅ Done (C = 0 until linking) | `services/priority.py` |
| Haversine nearby-report lookup (30 m / 30 d) | ✅ Done (lookup only) | `services/nearby.py` |
| Keyword category suggestion | ✅ Done (labelled "not AI") | `ai/text.py` |
| Image AI interface | 🟡 Interface only, shows "AI unavailable" | `ai/image.py` |
| Staff map (exact location) | ✅ Done | `/staff/map` |
| **Public map** | ❌ None (by design in Phase 1) | — |
| Duplicate linking, incident groups | ❌ Not started | Repo Phase 2 |
| Traffic video module | ❌ Not started | Repo Phase 3 |
| **OSM road graph, segments, congestion levels** | ❌ Not in repo at all | Synopsis Objective 2 & 3 |
| **Route recommendation (Dijkstra) + explanation** | ❌ Not in repo at all | Synopsis Objective 1 & 3 |
| **Instant road-condition reports with expiry** | ❌ Not in repo (complaints go through review) | Synopsis Objective 4 |
| Survey / awareness / usability evidence | ❌ Manual work, see `MANUAL_WORK.md` | Synopsis Objective 5 |

### Key finding — the repo and the synopsis are two halves of one product
The repo is a **civic-complaint portal** (CivicEye). The synopsis is a **traffic navigation prototype**. The synopsis's *core* deliverables — road graph, segment congestion, congestion-aware routing, expiring road reports — are **not built yet**, while the repo's repo-phase-2 (pothole/litter AI) is **not in the synopsis objectives** at all.

**Decision recommended to the team + guide:** keep the CivicEye name and Phase 1 as the *reporting + review back-office*, and add a **Navigation** layer on top. A pothole/waterlogging report then plays two roles: (a) a formal complaint a reviewer can route, and (b) a road-condition penalty that routing can use. This ties the two halves together cleanly and is a stronger story for the viva.

---

## 2. Objectives → deliverables traceability

| # | Synopsis objective | Deliverable | Acceptance test |
|---|---|---|---|
| O1 | Mobile-friendly map app: origin/destination, alternatives, cost/time, explanation | `/navigate` page + `/api/route` | 3 alternatives shown; each has time, distance, and a "why" sentence; works at 360 px width |
| O2 | YOLO + OpenCV vehicle counting on 2–3 recorded viewpoints; compare to manual; low/med/high | `traffic/` worker + `traffic_observations` | MAE / MAPE vs manual counts on ≥ 6 clips; thresholds documented in a table |
| O3 | Congestion-aware Dijkstra; evaluate on ≥ 10 test trips | `routing/` engine + evaluation notebook | Table of estimated vs measured time for ≥ 10 trips + distance-only baseline |
| O4 | User reports with type, location, timestamp, description, expiry | `road_reports` + `/reports` UI | Report visible to others ≤ 60 s after save; expires per category; reconfirm works |
| O5 | Survey 30–50, usability ≥ 15, awareness session + demo | `MANUAL_WORK.md` evidence + SUS export | Anonymised raw data, SUS scores, dated photos with consent |

---

## 3. Revised phase plan

Repo Phase 1 is complete. The remaining work is re-ordered so the **synopsis core ships first**, and the optional pothole/litter AI moves later.

| Phase | Name | Weeks | Scope | Exit criteria |
|---|---|---|---|---|
| **1** | Base app | done | Complaint workflow, roles, priority, staff map | ✅ already merged |
| **2** | Road network + road reports + public map | 2–3 | `scripts/build_graph.py` (OSMnx), `road_segments`, `road_reports` with expiry, public Leaflet map, report form, segment snapping | Graph covers study area; a report appears on the map for another user; expired reports vanish |
| **3** | Traffic video → congestion | 3–4 | Upload/registered clips, ROI + counting line, YOLO detect + track, DB job queue + worker, thresholds, charts, manual-count comparison | Observations stored per segment with timestamp; MAE report generated |
| **4** | Routing engine + navigation UI | 4–6 | Cost model, Dijkstra, k alternatives, explanation generator, distance-only baseline, `/navigate` | Route changes when a high-congestion observation or blockage report is added (automated test) |
| **5** | Evaluation, awareness, usability | 6–7 | ≥ 10 test trips, survey analysis, awareness session, SUS test | Evidence folder complete |
| **6** | Hardening + docs (+ optional image AI) | 7–8 | CSP, phone tests, accessibility pass, report/slides; pothole detector **only if time permits** | Clean `pytest`, real-phone test log, final report |
| *Optional* | Duplicate linking + image AI | stretch | Repo "phase 2" items: linking, incident groups, RDD2022/TACO model | Only if Phases 2–5 are finished and verified |

### Week-by-week (matches synopsis timeline)

| Week | Focus | Output |
|---|---|---|
| 1 | Guide approval, study area, survey launch, **repo audit + this plan** | Approved scope, survey live |
| 2 | Field recon, viewpoints picked, requirements, **graph extraction started** | Requirements doc, video plan |
| 3 | Record videos (peak + off-peak), `road_segments` table, report model + UI | Video dataset, basic public map |
| 4 | Detection + counting, thresholds | First counting results |
| 5 | Routing module, map integration, report → penalty wiring | Integrated prototype |
| 6 | Test trips, tuning, bug fixes | Test results |
| 7 | Awareness session, hands-on demo, usability testing | Participation records, SUS |
| 8 | Final evaluation, report, presentation | Final demo + documentation |

---

## 4. Team workstreams (suggested split — adjust to actual team size)

| Stream | Owns | Depends on |
|---|---|---|
| **A. Backend / data model** | Migrations, `road_segments`, `road_reports`, APIs, expiry job-on-read | — |
| **B. Computer vision** | Clip recording, ROI tool, detector wrapper, tracking, counting, manual-count sheets, threshold calibration | Permissions, A for storage |
| **C. Routing** | OSMnx graph, cost function, Dijkstra / alternatives, explanation text, evaluation trips | A (segments), B (observations) |
| **D. Frontend / UX** | Public map, report form, navigate page, congestion legend, mobile layout, accessibility | A, C APIs (can mock) |
| **E. Community + docs** | Survey, awareness session, SUS, consent forms, report, slides, budget log | Guide |

Every stream works behind **interfaces** (see `architecture.md`), so B and C can be developed with fake data before real videos exist.

---

## 5. Risks and mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Permission for video recording delayed | High | High | Start paperwork week 1; build the pipeline on public/stock or team-recorded clips from private premises; label them clearly |
| Count-based congestion misleads (few cars *because* jammed) | Medium | Medium | Also compute a **stopped/slow ratio** from tracks; document the limitation honestly |
| Videos are not live, so "current congestion" is stale | Certain | Medium | Use **time-of-day profiles** (peak / off-peak) + a visible "observed at …" label; stale data fades to "no data" |
| YOLO accuracy poor on two-wheelers / night / rain | Medium | Medium | Pick clips in daylight; report per-class error; test yolo n vs s |
| OSM data missing small lanes | Medium | Low | Manually verify graph against the field walk; patch with a small override CSV |
| Spam / false reports | Medium | Medium | Rate-limit, login required, reconfirm/dismiss votes, report-age shown, reviewer can clear |
| Ultralytics YOLO is AGPL-3.0 | Certain | Low (academic) | Acceptable for coursework with source on GitHub; note in report; fallback to an Apache/BSD detector if ever deployed publicly |
| No GPU | High | Medium | Use YOLO "nano" on CPU at 5 fps sampling; or free Colab for batch runs |
| Budget ₹1,500 | Certain | Medium | Everything free/open; no paid APIs, no domain; run on a college laptop |
| Overclaiming in the report | Medium | High | Follow wording rules in §7 |

---

## 6. Definition of done (project level)

1. A visitor on a phone can open the map, see active reports and congestion tags with **timestamps**, enter two points, and get ≥ 1 route with an explanation.
2. A logged-in user can report a road condition and another user sees it within a minute.
3. A recorded-video clip can be processed end-to-end and produce a stored, timestamped congestion level for a segment.
4. Adding a high-congestion observation or a blockage report **demonstrably changes the recommended route** (automated test + demo).
5. Evaluation tables exist with real numbers and stated limitations.
6. `pytest` green; real-phone test log exists; `MANUAL_WORK.md` ticked only with evidence.

---

## 7. Honesty rules for demos and the report

- Say **"periodic video observation"**, never "live traffic".
- Show **"observed N min ago"** on every congestion tag and report.
- Reviewer / officer accounts are **simulated roles**.
- Demo data stays labelled **DEMO**.
- Do not claim congestion reduction, accident reduction, or guaranteed repairs.
- Every number in the report must come from an actual run with its test conditions.

---

## 8. Immediate next steps (when you say "go")

1. Confirm the revised phase order with the guide.
2. Create branch `feat/phase2-road-network`.
3. Add migration: `road_segments`, `road_reports`, `report_confirmations`.
4. Write `scripts/build_graph.py` (OSMnx → GraphML + segments table).
5. Build public map + report form; add tests for expiry and snapping.
6. Meanwhile, Stream B records a first 60-second clip to test the counting pipeline.