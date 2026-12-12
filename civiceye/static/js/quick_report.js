(function () {
  "use strict";
  const input = document.getElementById("report-location");
  const typeEl = document.getElementById("type");
  const expiresEl = document.getElementById("expires-text");
  function showExpiry() {
    const opt = typeEl.options[typeEl.selectedIndex];
    expiresEl.textContent = "Expires automatically after " + opt.dataset.expires + ".";
  }
  typeEl.addEventListener("change", showExpiry);
  showExpiry();

  const el = document.getElementById("report-map");
  let marker = null;
  let map = null;
  function setPoint(lat, lon, pan) {
    input.value = lat.toFixed(6) + ", " + lon.toFixed(6);
    if (!map) return;
    if (marker) marker.setLatLng([lat, lon]);
    else marker = L.marker([lat, lon], { draggable: true, title: "Report location" }).addTo(map)
      .on("dragend", function () { const p = marker.getLatLng(); setPoint(p.lat, p.lng, false); });
    if (pan) map.setView([lat, lon], 17);
  }
  if (el && typeof L !== "undefined") {
    map = L.map(el).setView([parseFloat(el.dataset.centerLat), parseFloat(el.dataset.centerLon)], 15);
    L.tileLayer(el.dataset.tiles, { maxZoom: 19, attribution: el.dataset.attribution }).addTo(map);
    map.on("click", function (e) { setPoint(e.latlng.lat, e.latlng.lng, false); });
  }
  input.addEventListener("change", function () {
    const p = input.value.split(",").map(function (s) { return parseFloat(s.trim()); });
    if (p.length === 2 && isFinite(p[0]) && isFinite(p[1])) setPoint(p[0], p[1], true);
  });
  if (input.value) input.dispatchEvent(new Event("change"));

  document.getElementById("use-location").addEventListener("click", function () {
    if (!navigator.geolocation) { alert("Location is not available in this browser. Click the map instead."); return; }
    navigator.geolocation.getCurrentPosition(function (pos) {
      setPoint(pos.coords.latitude, pos.coords.longitude, true);
    }, function () { alert("Location permission denied. Click the map instead."); });
  });
})();
