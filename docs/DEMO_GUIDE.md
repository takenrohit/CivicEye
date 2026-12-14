# Presentation demo guide

What this demo shows: **a citizen photographs a pothole → a reviewer confirms it → the route planner
avoids that road**. About 8 minutes.

## One-time setup (before the presentation, needs internet)

```powershell
.\.venv\Scripts\pip install -r requirements-dev.txt
.\.venv\Scripts\flask --app wsgi db upgrade
.\.venv\Scripts\flask --app wsgi init-departments
.\.venv\Scripts\flask --app wsgi build-graph          # downloads ~1.5 km of roads around DSCE from OpenStreetMap
.\.venv\Scripts\flask --app wsgi create-admin         # your own admin account
.\.venv\Scripts\flask --app wsgi seed-demo --count 40 --yes   # optional synthetic DEMO data; prints demo passwords
.\.venv\Scripts\flask --app wsgi sync-routing
```

Start the app: `.\.venv\Scripts\flask --app wsgi run`, open http://127.0.0.1:5000.
The laptop needs internet during the demo for map tiles.

Rehearse with the automatic check: `.\.venv\Scripts\python scripts\navigate_smoke.py --headed`.

## Demo script

1. **Problem (30 s).** Open `/`. Potholes in Bengaluru are reported scattered across channels; drivers
   find out only when they hit them. CivicEye links citizen photo reports to route planning.
2. **Route before the report (1 min).** Open **Route planner**, Data = *Pilot data*. Click a start A
   and destination B on a road near DSCE. Shortest and recommended routes are the same ("No active
   reports on the shortest route"). Note the point on the route where you will "report" the pothole.
3. **Citizen reports (2 min).** In a private window, register a citizen → **Report an issue** →
   choose a photo, describe it, click the map exactly on that road point, category *Pothole*, consent,
   submit. Show the complaint ID. Point out "Image AI: unavailable" (see limitations below).
4. **Not yet trusted (30 s).** Back in the route planner press **Get route** again: the route has
   not changed. Unreviewed reports never reroute everyone (prevents fake reports).
5. **Reviewer confirms (1.5 min).** Sign in as admin → **Complaints** → open the new one → *Confirm
   category* = Pothole → *Review risk* = 5. The message says **"Route planner: now avoids this road."**
   The review page shows **"Affects routing"**.
6. **Route changes (1.5 min).** Route planner → **Get route** (or wait up to 30 s for the marker).
   A red **P** marker with a yellow ring appears; the green recommended route now detours, the
   grey dashed shortest route still goes through it, and the panel explains:
   "Avoids: pothole (reviewed risk 5/5, reviewer-verified …): +300 s".
7. **Repair closes the loop (1 min).** As reviewer move it Under Review → Assigned → In Progress →
   Resolved with a note. Get route again: the original route is back.
8. **Other features (if time).** Road map (`/map`), quick road reports with confirm/dismiss votes,
   Data = *Demo data* shows 40 synthetic reports, reviewer dashboard, audit history.

Tip: if step 6 doesn't detour, the road has no alternative nearby. Use risk 5 and pick A/B so that a
parallel street exists (rehearse once).

## Optional: traffic video → congestion → route (2 minutes)

Needs `pip install -r requirements-traffic.txt` and internet once to download the YOLO weights.

1. Make a rehearsal clip: `.\.venv\Scripts\python scripts\make_test_clip.py --mode jam --out instance\test_clip_jam.mp4`
   (synthetic, buses standing still). For a real pilot, use your own short clip from a fixed camera.
2. Sign in as the **demo reviewer** (keeps the result in DEMO data) → **Traffic video** → **Add Viewpoint**:
   name, and the latitude/longitude of a point on a road the demo route uses (within 40 m of the road).
   Optional count line: `[[640,0],[640,720]]`.
3. Upload the clip for that viewpoint (recorded now) → **Run YOLO**. The job shows the vehicle counts, the
   level **high** ("relative density"), how many road segments it covers, and an annotated **Preview** frame.
4. Route planner, Data = Demo data → plan a route along that road. The road is drawn with the congestion
   layer, the recommended route avoids it, and the panel says
   "high relative traffic density (camera '…', recorded N min ago): travel time x2.6".
5. Say honestly: this is a recorded clip, the level is relative for that camera, and a reading stops
   affecting routes 3 hours after recording.

## What to say honestly

- **Pothole detection from photos/camera is not trained yet.** The app shows "AI unavailable" and a
  human confirms the category. Next phase: train a YOLO pothole model on a licensed dataset (RDD2022
  etc.) and run it on uploaded photos and dashcam video with GPS.
- **Routing is Dijkstra** (a classic shortest-path algorithm) over OpenStreetMap roads, with penalties
  from confirmed reports. The AI part is detection; the routing itself is not AI.
- Times use assumed speeds; this is not live traffic and not an official navigation service.
- Penalty values are design choices, not validated. Study area: ~1.5 km around DSCE.
- Reviewer accounts are simulated project roles.
