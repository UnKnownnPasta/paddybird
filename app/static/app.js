"use strict";
// One map. Tap a unit to see its call; tap wet or dry at a planned stop to record a check.
// Checks wait in this phone's storage until the server confirms them.
const $ = (id) => document.getElementById(id);
const load = (key, fallback) => JSON.parse(localStorage.getItem(key) ?? JSON.stringify(fallback));
const store = (key, value) => localStorage.setItem(key, JSON.stringify(value));
const outbox = () => load("outbox", []);
const say = (text) => { $("status").textContent = text; };
const pct = (x) => Math.round(100 * x) + "%";
const UNDO_MS = 6000;                       // a check can be undone for this long before it is sent
const ROUTE = ["#111", "#a3005c", "#00693e"];
const COLOR = { above: "#0a58ca", below: "#d97700" };

let today, shapes, area = load("area", "godavari"), chosen = null, group = null, place = null, sending = false;
const boxes = {};

const map = L.map("map", { zoomControl: false, attributionControl: false, zoomSnap: 0.25 });
L.control.attribution({ prefix: false }).addTo(map);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap contributors" }).addTo(map);
const drawn = L.layerGroup().addTo(map);
const far = L.layerGroup();                 // dots that stand in for units too small to see
const me = L.circleMarker([0, 0], { radius: 8, color: "#fff", weight: 3, fillColor: "#111", fillOpacity: 1 });

// Text is always set as text, never as HTML
function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k in node ? node[k] = v : node.setAttribute(k, v);
  node.append(...children);
  return node;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.append(document.createElementNS("http://www.w3.org/2000/svg", "use"));
  svg.firstChild.setAttribute("href", "#" + name);
  svg.setAttribute("aria-hidden", "true");
  return svg;
}

const unit = (id) => today.units.find((u) => u.id === id);
const stopOf = (id) => today.routes.flatMap((r) => r.stops).find((s) => s.unit_id === id);
const counts = (id, h) => unit(id).inputs.n[h] + outbox().filter((c) => c.unit_id === id && c.stratum === h && !c.problem).length;
const left = (s, h) => (h ? s.flooded : s.dry) - counts(s.unit_id, h);

function style(u) {
  const sure = 0.1 + 1.4 * (u.p_right - 0.5);
  return { color: u.id === chosen ? "#000" : COLOR[u.call], weight: u.id === chosen ? 4 : u.area === "india" ? 3 : 1,
    fillColor: COLOR[u.call], fillOpacity: u.area === "india" ? 0 : sure };
}

function draw(fit) {
  drawn.clearLayers(); far.clearLayers();
  for (const b of document.querySelectorAll("#area button")) b.setAttribute("aria-pressed", b.dataset.area === area);
  const list = today.units.filter((u) => u.area === area);
  if (area === "india") {
    for (const [chip, box] of Object.entries(shapes.flood)) {
      L.imageOverlay("/flood/" + chip + ".png", box, { attribution: "Copernicus Sentinel, Sen1Floods11, ESA WorldCover" }).addTo(drawn);
      const above = list.some((u) => u.id.startsWith(chip + "_") && u.call === "above");
      L.circleMarker(L.latLngBounds(box).getCenter(), { radius: 11, color: "#fff", weight: 2, fillColor: COLOR[above ? "above" : "below"], fillOpacity: 1 })
        .on("click", () => map.fitBounds(box)).addTo(far);
    }
  }
  for (const u of list) boxes[u.id] = L.rectangle(shapes.units[u.id], style(u)).on("click", () => choose(u.id)).addTo(drawn);
  if (area === "godavari") {
    L.polyline(shapes.wet_roads, { color: "#0a58ca", weight: 2, interactive: false }).addTo(drawn);
    shapes.routes.forEach((line, i) => L.polyline(line, { color: ROUTE[i], weight: 4, interactive: false }).addTo(drawn));
    today.routes.forEach((r, i) => r.stops.forEach((s, k) => {
      const finished = left(s, 0) <= 0 && left(s, 1) <= 0;
      L.marker(L.latLngBounds(shapes.units[s.unit_id]).getCenter(), { alt: r.officer + ", stop " + (k + 1),
        icon: L.divIcon({ className: "stop r" + i + (finished ? " finished" : ""), html: String(k + 1), iconSize: [24, 24] }) })
        .on("click", () => choose(s.unit_id)).addTo(drawn);
    }));
  }
  if (fit) map.fitBounds(L.latLngBounds(list.map((u) => shapes.units[u.id]).flat()), { padding: [8, 8] });
  zoomed();
}
function zoomed() { area === "india" && map.getZoom() < 11 ? far.addTo(map) : far.remove(); }

function choose(id) {
  const before = chosen;
  chosen = id; group = null;
  for (const i of [before, id]) if (i && boxes[i]) boxes[i].setStyle(style(unit(i)));
  if (id) boxes[id].bringToFront();
  sheet();
  if (id) map.fitBounds(shapes.units[id], { maxZoom: area === "india" ? 14 : 13, paddingBottomRight: [0, $("sheet").offsetHeight] });
}

function sheet() {
  const box = $("sheet");
  box.hidden = !chosen;
  if (!chosen) return;
  const u = unit(chosen), stop = stopOf(chosen), kind = u.call === "above" ? "wet" : "dry";
  const at = L.latLngBounds(shapes.units[chosen]).getCenter();
  const mark = (cls, from, to) => { const i = el("i", { className: cls }); i.style.left = pct(from); if (to !== undefined) i.style.width = 100 * (to - from) + "%"; return i; };
  const label = el("small", {}, pct(today.tau)); label.style.left = pct(today.tau);
  const parts = [
    el("div", { className: "row " + kind }, icon(kind), el("span", { className: "big" }, pct(u.share)), el("span", { title: u.evidence + ". Receipt " + u.receipt }, pct(u.p_right) + " sure"),
      el("a", { className: "icon", href: "https://www.google.com/maps/dir/?api=1&destination=" + at.lat + "," + at.lng, target: "_blank", rel: "noopener noreferrer", "aria-label": "Directions" }, icon("go")),
      el("button", { "aria-label": "Close", onclick: () => choose(null) }, icon("close"))),
    el("div", { className: "gauge " + kind, role: "img", "aria-label": pct(u.share) + " flooded, likely " + pct(u.low) + " to " + pct(u.high) + ". The line is at " + pct(today.tau) + "." },
      mark("range", u.low, u.high), mark("share", u.share), mark("line", today.tau), label)];
  if (stop) {
    if (group === null || left(stop, group) <= 0) group = left(stop, 1) > 0 ? 1 : left(stop, 0) > 0 ? 0 : null;
    const dots = [1, 0].flatMap((h) => Array.from({ length: h ? stop.flooded : stop.dry }, (_, i) => {
      const done = i < counts(chosen, h), next = h === group && i === counts(chosen, h);
      return el("button", { className: (h ? "wet" : "dry") + (done ? " done" : ""), disabled: done, "aria-pressed": next,
        "aria-label": "Plot the map shows " + (h ? "flooded" : "dry") + (done ? ", checked" : ""), onclick: () => { group = h; sheet(); } });
    }));
    const answer = (flooded) => el("button", { className: flooded ? "wet" : "dry", disabled: group === null, onclick: () => record(flooded) }, icon(flooded ? "wet" : "dry"), flooded ? "Wet" : "Dry");
    parts.push(el("div", { className: "row dots" }, ...dots), el("div", { className: "row answer" }, answer(true), answer(false),
      ...(outbox().some((c) => c.unit_id === chosen && !c.problem) ? [undoButton()] : [])));
  }
  box.replaceChildren(...parts);
}

const undoButton = () => {
  const b = el("button", { "aria-label": "Undo last check", onclick: () => {
    const last = outbox().filter((c) => c.unit_id === chosen && !c.problem).pop();
    if (last && !sending) store("outbox", outbox().filter((c) => c.id !== last.id));
    changed();
  } }, icon("undo"));
  b.style.flex = "0 0 56px"; b.style.background = "#fff"; b.style.color = "#000";
  return b;
};

function record(flooded) {
  store("outbox", [...outbox(), { id: crypto.randomUUID(), unit_id: chosen, stratum: group, flooded, checked_at: new Date().toISOString(),
    ...(place && { lat: place.lat, lon: place.lng }) }]);
  changed();
  setTimeout(send, UNDO_MS + 200);
}

function changed() {
  $("outbox").querySelector("b").textContent = outbox().length || "";
  if (today && shapes) { draw(); if (!$("code")) sheet(); }
}

function signIn() {
  if (chosen) choose(null);
  const code = el("input", { type: "password", id: "code", value: load("code", ""), placeholder: "Officer code", "aria-label": "Officer code", autocomplete: "off" });
  const bad = outbox().filter((c) => c.problem);
  const form = el("form", { className: "row" }, code, el("button", { className: "solid", "aria-label": "Save code and send" }, icon("send")),
    el("button", { type: "button", "aria-label": "Close", onclick: () => { $("sheet").replaceChildren(); $("sheet").hidden = true; } }, icon("close")));
  form.onsubmit = (e) => { e.preventDefault(); store("code", code.value.trim()); $("sheet").replaceChildren(); $("sheet").hidden = true; say(""); send(); };
  $("sheet").replaceChildren(form, ...(bad.length ? [el("div", { className: "row" }, bad.length + " refused",
    el("button", { onclick: () => { store("outbox", outbox().filter((c) => !c.problem)); changed(); signIn(); } }, "Delete"))] : []));
  $("sheet").hidden = false;
  code.focus();
}

async function refresh() {
  try {
    const [a, b] = await Promise.all([fetch("/api/today"), shapes ? null : fetch("/map.json")]);
    if (!a.ok || (b && !b.ok)) throw new Error("bad answer");
    today = await a.json();
    if (b) shapes = await b.json();
    say(a.headers.has("x-saved-copy") ? "Offline" : "");
  } catch { say("Offline"); }
}

async function send() {
  const ready = () => outbox().filter((c) => !c.problem && Date.now() - Date.parse(c.checked_at) >= UNDO_MS);
  if (sending || !ready().length) return;
  if (!load("code", "")) { say("Officer code needed"); return; }
  sending = true;
  let sent = 0, message = "";
  try {
    for (const check of ready()) {
      const r = await fetch("/api/checks", { method: "POST", body: JSON.stringify(check),
        headers: { "Content-Type": "application/json", Authorization: "Bearer " + load("code", "") } });
      if (r.ok) { store("outbox", outbox().filter((x) => x.id !== check.id)); sent++; continue; }
      if (r.status === 422) { store("outbox", outbox().map((x) => x.id === check.id ? { ...x, problem: true } : x)); message = "Check refused"; continue; }
      message = r.status === 401 ? "Wrong officer code" : "Not sent, kept on phone";
      break;
    }
  } catch { message = "Offline"; }
  sending = false;
  if (sent) await refresh();
  if (message) say(message);
  changed();
}

$("area").onclick = (e) => { if (!e.target.dataset.area) return; if (chosen) choose(null); area = e.target.dataset.area; store("area", area); draw(true); };
$("outbox").onclick = signIn;
$("least").onclick = () => { const l = today.units.filter((u) => u.area === area); choose(l[(l.findIndex((u) => u.id === chosen) + 1) % l.length].id); };
$("locate").onclick = () => {
  const on = $("locate").getAttribute("aria-pressed") !== "true";
  $("locate").setAttribute("aria-pressed", on);
  if (on) map.locate({ watch: true, enableHighAccuracy: true }); else { map.stopLocate(); me.remove(); place = null; }
};
map.on("locationfound", (e) => { if (!place) map.panTo(e.latlng); place = e.latlng; me.setLatLng(place).addTo(map); });
map.on("locationerror", () => { say("No location"); map.stopLocate(); me.remove(); place = null; $("locate").setAttribute("aria-pressed", false); });
map.on("zoomend", zoomed);
addEventListener("online", async () => { await refresh(); changed(); send(); });
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
refresh().then(() => { if (!today || !shapes) return; draw(true); changed(); send(); });
