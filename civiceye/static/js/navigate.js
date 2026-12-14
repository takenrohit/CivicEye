(function () {
  "use strict";
  const el = document.getElementById("route-map");
  if (!el || typeof L === "undefined") return;
  const map = L.map(el).setView([parseFloat(el.dataset.centerLat), parseFloat(el.dataset.centerLon)],
    parseInt(el.dataset.zoom, 10));
  L.tileLayer(el.dataset.tiles, { maxZoom: 19, attribution: el.dataset.attribution }).addTo(map);

  const statusEl = document.getElementById("status");
  const resultsEl = document.getElementById("results");
  const dataEl = document.getElementById("data");
  const countEl = document.getElementById("report-count");
  const routeLayer = L.layerGroup().addTo(map);
  const reportLayer = L.layerGroup().addTo(map);
  let A = null, B = null;

  function pin(label, color) {
    return L.divIcon({
      className: "", iconSize: [28, 28], iconAnchor: [14, 14],
      html: '<div style="width:28px;height:28px;border-radius:50%;background:' + color +
        ';color:#fff;font:700 14px/24px sans-serif;text-align:center;border:2px solid #fff;box-shadow:0 0 3px #000">' +
        label + "</div>"
    });
  }
  function setPoint(which, latlng) {
    // A/B colours differ from route lines (green) and pothole markers (red).
    const icon = pin(which, which === "A" ? "#212529" : "#6f42c1");
    if (which === "A") {
      if (A) A.setLatLng(latlng); else { A = L.marker(latlng, { icon: icon, draggable: true, title: "Start A" }).addTo(map); A.on("dragend", plan); }
    } else {
      if (B) B.setLatLng(latlng); else { B = L.marker(latlng, { icon: icon, draggable: true, title: "Destination B" }).addTo(map); B.on("dragend", plan); }
    }
    document.getElementById(which === "A" ? "a-input" : "b-input").value =
      latlng.lat.toFixed(6) + ", " + latlng.lng.toFixed(6);
  }

  map.on("click", function (e) {
    if (!A) { setPoint("A", e.latlng); statusEl.textContent = "Now click the destination B."; return; }
    if (!B) { setPoint("B", e.latlng); plan(); return; }
    setPoint("B", e.latlng);  // later clicks move the destination
    plan();
  });

  // ---- Reports layer (refreshes so new reports appear without reloading) ----
  const TYPE = { pothole: ["P", "#dc3545"], waterlogging: ["W", "#0d6efd"] };
  function loadReports() {
    const b = map.getBounds().pad(0.3);
    const bbox = [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()].join(",");
    fetch("/api/reports?data=" + dataEl.value + "&bbox=" + encodeURIComponent(bbox), { credentials: "same-origin" })
      .then(function (r) { return r.json(); }).then(function (d) {
        reportLayer.clearLayers();
        const feats = d.features || [];
        countEl.textContent = feats.length;
        feats.forEach(function (f) {
          const p = f.properties;
          const t = TYPE[p.type] || ["!", "#212529"];
          const ring = p.verified ? "box-shadow:0 0 0 3px #ffc107;" : "";
          const icon = L.divIcon({ className: "", iconSize: [22, 22], iconAnchor: [11, 11],
            html: '<div style="width:22px;height:22px;border-radius:50%;background:' + t[1] + ';color:#fff;' +
              'font:700 12px/22px sans-serif;text-align:center;' + ring + '">' + t[0] + "</div>" });
          const box = document.createElement("div");
          const title = document.createElement("strong");
          title.textContent = p.type.replace("_", " ") + (p.severity ? " (risk " + p.severity + "/5)" : "");
          box.appendChild(title);
          box.appendChild(document.createElement("br"));
          box.appendChild(document.createTextNode(
            (p.verified ? "Reviewer-verified from a photo report. " : "Quick report (unverified counts at half weight). ") +
            (p.segment_name ? "Road: " + p.segment_name + ". " : "") +
            "Reported " + (p.age_minutes < 120 ? p.age_minutes + " min" : Math.round(p.age_minutes / 60) + " h") + " ago." +
            (p.affects_routing ? "" : " Not on a mapped road, so it does not affect routes.")));
          L.marker([p.latitude, p.longitude], { icon: icon, title: p.type, keyboard: true }).bindPopup(box).addTo(reportLayer);
        });
      }).catch(function () { countEl.textContent = "?"; });
  }

  // ---- Routing ----
  function card(cls, titleText, rows, reasons) {
    const c = document.createElement("div");
    c.className = "card mb-2 route-card " + cls;
    const body = document.createElement("div");
    body.className = "card-body py-2 small";
    const h = document.createElement("div");
    h.className = "fw-semibold";
    h.textContent = titleText;
    body.appendChild(h);
    rows.forEach(function (t) { const d = document.createElement("div"); d.textContent = t; body.appendChild(d); });
    if (reasons && reasons.length) {
      const ul = document.createElement("ul");
      ul.className = "mb-0 ps-3";
      reasons.forEach(function (t) { const li = document.createElement("li"); li.textContent = t; ul.appendChild(li); });
      body.appendChild(ul);
    }
    c.appendChild(body);
    return c;
  }

  function plan() {
    if (!A || !B) return;
    const a = A.getLatLng(), b = B.getLatLng();
    statusEl.textContent = "Finding routes…";
    const q = "from=" + a.lat + "," + a.lng + "&to=" + b.lat + "," + b.lng + "&data=" + dataEl.value;
    fetch("/api/route?" + q, { credentials: "same-origin" }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok, j: j }; });
    }).then(function (res) {
      routeLayer.clearLayers();
      resultsEl.replaceChildren();
      if (!res.ok) { statusEl.textContent = res.j.error || "Routing failed."; return; }
      const d = res.j;
      const routes = d.routes || [];
      const base = routes.find(function (r) { return r.baseline; });
      const rec = routes.find(function (r) { return r.recommended; });
      // Draw baseline first so the recommended route is on top.
      if (base) L.polyline(base.coords, { color: "#6c757d", weight: 5, opacity: 0.8, dashArray: "8,8" }).addTo(routeLayer);
      routes.forEach(function (r) {
        if (r.baseline || r.recommended) return;
        L.polyline(r.coords, { color: "#0d6efd", weight: 3, opacity: 0.6 }).addTo(routeLayer);
      });
      if (rec) L.polyline(rec.coords, { color: "#198754", weight: 7, opacity: 0.9 }).addTo(routeLayer);

      if (d.avoided && d.avoided.length) {
        statusEl.textContent = "The recommended route avoids " + d.avoided.length + " reported problem(s) on the shortest route.";
      } else if (d.same_as_shortest) {
        statusEl.textContent = "No active reports on the shortest route, so the recommended route is the shortest one.";
      } else {
        statusEl.textContent = "Routes found.";
      }
      if (rec) {
        const extra = base ? Math.round(rec.distance_m - base.distance_m) : 0;
        resultsEl.appendChild(card("", "Recommended route",
          [(rec.distance_m / 1000).toFixed(2) + " km · about " + Math.round(rec.free_flow_seconds / 60 * 10) / 10 + " min at assumed speeds" +
            (base && extra > 0 ? " · " + extra + " m longer than shortest" : "")],
          (d.avoided && d.avoided.length ? ["Avoids: " + d.avoided.join("; ")] : []).concat(
            rec.reasons.length ? ["Still passes: " + rec.reasons.join("; ")] : [])));
      }
      routes.forEach(function (r, i) {
        if (r.baseline || r.recommended) return;
        resultsEl.appendChild(card("alt", "Alternative",
          [(r.distance_m / 1000).toFixed(2) + " km"], r.reasons.length ? ["Passes: " + r.reasons.join("; ")] : []));
      });
      if (base) {
        resultsEl.appendChild(card("base", "Shortest distance (ignores reports)",
          [(base.distance_m / 1000).toFixed(2) + " km"], []));
      }
      const note = document.createElement("p");
      note.className = "small text-muted";
      note.textContent = d.note + " Data: " + d.data_label + ".";
      resultsEl.appendChild(note);
      if (d.bounds) {
        // Keep the clicked A and B visible too, not just the snapped route.
        const bb = L.latLngBounds(d.bounds).extend(A.getLatLng()).extend(B.getLatLng());
        map.fitBounds(bb, { padding: [30, 30], maxZoom: 17 });
      }
    }).catch(function () { statusEl.textContent = "Routing failed (network error)."; });
  }

  function parse(s) {
    const p = (s || "").split(",").map(function (x) { return parseFloat(x.trim()); });
    return p.length === 2 && isFinite(p[0]) && isFinite(p[1]) ? L.latLng(p[0], p[1]) : null;
  }
  document.getElementById("apply-inputs").addEventListener("click", function () {
    const a = parse(document.getElementById("a-input").value), b = parse(document.getElementById("b-input").value);
    if (!a || !b) { statusEl.textContent = "Enter both points as: latitude, longitude"; return; }
    setPoint("A", a); setPoint("B", b); plan();
  });
  document.getElementById("swap").addEventListener("click", function () {
    if (!A || !B) return;
    const a = A.getLatLng(), b = B.getLatLng();
    setPoint("A", b); setPoint("B", a); plan();
  });
  document.getElementById("clear").addEventListener("click", function () {
    if (A) map.removeLayer(A); if (B) map.removeLayer(B);
    A = B = null; routeLayer.clearLayers(); resultsEl.replaceChildren();
    statusEl.textContent = "Click the map to set the start point A.";
  });
  document.getElementById("use-loc").addEventListener("click", function () {
    if (!navigator.geolocation) { statusEl.textContent = "Location is not available in this browser."; return; }
    statusEl.textContent = "Requesting your location…";
    navigator.geolocation.getCurrentPosition(function (p) {
      setPoint("A", L.latLng(p.coords.latitude, p.coords.longitude));
      map.setView(A.getLatLng(), 16);
      statusEl.textContent = B ? "" : "Start set. Click the destination B.";
      plan();
    }, function () { statusEl.textContent = "Location permission denied; click the map instead."; });
  });
  // ---- Congestion layer (relative density from recorded video, per fixed camera) ----
  const congestionLayer = L.layerGroup().addTo(map);
  const congEl = document.getElementById("congestion-count");
  // Style differs by colour AND line pattern/width so it does not rely on colour alone.
  const CONG = {
    high: { color: "#dc3545", weight: 8, opacity: 0.55 },
    medium: { color: "#fd7e14", weight: 6, opacity: 0.55, dashArray: "10,6" },
    low: { color: "#20c997", weight: 4, opacity: 0.5, dashArray: "2,6" }
  };
  function loadCongestion() {
    fetch("/api/segments?observed=1&data=" + dataEl.value, { credentials: "same-origin" })
      .then(function (r) { return r.json(); }).then(function (d) {
        congestionLayer.clearLayers();
        let used = 0;
        (d.features || []).forEach(function (f) {
          const p = f.properties;
          if (!p.level || !f.geometry || !f.geometry.coordinates.length) return;
          const style = Object.assign({}, CONG[p.level] || CONG.low);
          if (!p.used_in_routing) { style.opacity = 0.2; }
          else used += 1;
          const coords = f.geometry.coordinates.map(function (c) { return [c[1], c[0]]; });
          const age = p.age_minutes < 120 ? p.age_minutes + " min" : Math.round(p.age_minutes / 60) + " h";
          L.polyline(coords, style).bindTooltip(
            (p.name || "Road") + ": " + p.level + " relative traffic density (" + p.pcu_per_min +
            " PCU/min, " + Math.round(p.stopped_ratio * 100) + "% stopped), recorded " + age + " ago. " +
            (p.used_in_routing ? "Used in routing." : "Too old, not used in routing."), { sticky: true }
          ).addTo(congestionLayer);
        });
        congEl.textContent = used;
        congestionLayer.eachLayer(function (l) { l.bringToBack(); });
      }).catch(function () { congEl.textContent = "?"; });
  }

  dataEl.addEventListener("change", function () { loadReports(); loadCongestion(); plan(); });
  map.on("moveend", loadReports);
  loadReports();
  loadCongestion();
  setInterval(function () { loadReports(); loadCongestion(); }, 30000);
})();
