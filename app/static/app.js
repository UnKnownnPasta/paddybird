"use strict";
// One map. Tap a unit to see its call; tap wet or dry at a planned stop to record a check.
// Checks wait in this phone's storage until the server confirms them.
const $ = (id) => document.getElementById(id);
const load = (key, fallback) => JSON.parse(localStorage.getItem(key) ?? JSON.stringify(fallback));
const store = (key, value) => localStorage.setItem(key, JSON.stringify(value));
const outbox = () => load("outbox", []);
const say = (text) => { $("status").textContent = text; };
const pct = (x) => Math.round(100 * x) + "%";
const sure = (p) => Math.min(99, Math.round(100 * p)) + "% sure";       // an estimate is never certain
const UNDO_MS = 6000;                       // a check can be undone for this long before it is sent
const ROUTE = ["#111", "#a3005c", "#00693e"];
const COLOR = { above: "#0a58ca", below: "#d97700" };

const INDIA = [[8, 69], [34, 96]], FIELD_ZOOM = 14;
let run = null;                             // the live analysis on screen
let today, shapes, area = load("view", "live"), chosen = null, group = null, place = null, sending = false;
const boxes = {};

const map = L.map("map", { zoomControl: false, attributionControl: false, zoomSnap: 0.25 });
L.control.attribution({ prefix: false }).addTo(map);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 17, className: "streets", attribution: "© OpenStreetMap contributors" }).addTo(map);
const satellite = L.tileLayer("https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2025_3857/default/g/{z}/{y}/{x}.jpg", { maxZoom: 17, maxNativeZoom: 14,
  attribution: "Sentinel-2 cloudless (s2maps.eu) by EOX, contains modified Copernicus Sentinel data 2025" });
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
  const shade = 0.1 + 1.4 * (u.p_right - 0.5);
  return { color: u.id === chosen ? "#000" : COLOR[u.call], weight: u.id === chosen ? 4 : u.area === "india" ? 3 : 1,
    fillColor: COLOR[u.call], fillOpacity: u.area === "india" ? 0 : shade };
}

function draw(fit) {
  if (area === "live" && !fit) return;          // a live result stays until the next tap
  drawn.clearLayers(); far.clearLayers();
  for (const b of document.querySelectorAll("#area button")) b.setAttribute("aria-pressed", b.dataset.area === area);
  document.body.classList.toggle("live", area === "live");
  $("live").hidden = area !== "live"; $("key").hidden = $("least").hidden = area === "live";
  if (area === "live") { panel(); map.fitBounds(INDIA, { paddingBottomRight: innerWidth >= 900 ? [$("live").offsetWidth, 0] : [0, $("live").offsetHeight] }); zoomed(); return; }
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
function zoomed() {
  area === "india" && map.getZoom() < 11 ? far.addTo(map) : far.remove();
  area === "live" && map.getZoom() >= FIELD_ZOOM - 2 ? satellite.addTo(map) : satellite.remove();
  if (!run) panel();
}

// ---- live: tap a field, watch the satellite images arrive
function ms(x) { return x >= 1000 ? (x / 1000).toFixed(1) + " s" : Math.round(x) + " ms"; }
const mb = (kb) => kb >= 1024 ? (kb / 1024).toFixed(1) + " MB" : Math.round(kb) + " KB";
const day = (iso) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

const LAYERS = ["Start", "Layer 1, data", "Layer 2, map", "Layer 3, estimate", "Layer 4, route"], IMAGES = ["Before VV", "After VV", "Before VH", "After VH", "Cropland"];
const stages = [...document.querySelectorAll("#stages button")], cards = [...document.querySelectorAll("#cards article")];
const blank = () => ({ stop: new AbortController(), start: performance.now(), layers: {}, begun: {}, steps: [], images: {}, picked: null });
let warm = blank();                         // getting ready when the page opens; a run replaces it on screen

function stopLive() {
  if (run) { run.stop.abort(); clearInterval(run.clock); run = null; }
  document.body.classList.remove("open");
}

// Reads one JSON event per line and draws after each batch. `r` is a run or the warm-up.
async function listen(r, res) {
  r.first = performance.now() - r.start;
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done || r.stop.signal.aborted) break;
    const lines = (rest + value).split("\n"); rest = lines.pop();
    for (const line of lines) take(r, JSON.parse(line));
    panel();
  }
}

function take(r, e) {
  if (e.type === "server") r.region = e.region;
  if (e.type === "layer") {
    r.layers[e.n] = e.state === "start" ? { state: "on", at: e.at, since: r.layers[e.n]?.since ?? performance.now() } : { state: e.state, ms: e.at - r.layers[e.n].at };
    if (r === run) $("heard").textContent = LAYERS[e.n] + ({ start: " started", done: " done", failed: " stopped" })[e.state];
  }
  if (e.type === "begin") r.begun[e.name] = { ...e, since: performance.now() };
  if (e.type === "step") { delete r.begun[e.name]; r.steps.push(e); }
  if (e.type === "image") { r.images[e.name] = e; overlay(e); }
  if (e.type === "error") fail(r, e.message);
  if (e.type === "answer") { r.answer = e; r.total = performance.now() - r.start; r.field.setStyle({ dashArray: null }); }
  if (e.type === "ask") r.ask = { ...e, from: performance.now() - e.at };       // `from` lines this clock up with the server's
  if (e.type === "route") { r.route = e; if (e.units) drive(e); }
}

function fail(r, message) {
  r.error = message; r.begun = {};
  for (const l of Object.values(r.layers)) if (l.state === "on") l.state = "failed";
  if (r === run) $("heard").textContent = message;
}

async function prepare() {
  const r = warm = blank(), tick = setInterval(() => run || panel(), 100);
  r.layers[0] = { state: "on", at: 0, since: r.start };
  try {
    const res = await fetch("/api/ready");
    if (!res.ok) throw new Error("Not ready. Reload the page.");
    await listen(r, res);
  } catch (e) { fail(r, e instanceof TypeError ? "Offline" : e.message); }
  clearInterval(tick);
  panel();
}

async function analyse(at) {
  stopLive();
  drawn.clearLayers();
  const r = run = Object.assign(blank(), { at }), size = load("size", 1000);
  r.layers[0] = { state: "on", at: 0, since: r.start };
  const dLat = size / 2 / 110570, dLon = size / 2 / (111320 * Math.cos(at.lat * Math.PI / 180));
  r.field = L.rectangle([[at.lat - dLat, at.lng - dLon], [at.lat + dLat, at.lng + dLon]], { color: "#fff", weight: 4, fill: false, dashArray: "8 6", interactive: false }).addTo(drawn);
  say(""); document.body.classList.add("open"); panel(); $("live").scrollTop = 0;
  map.fitBounds(L.latLng(at).toBounds(5300), { paddingBottomRight: innerWidth >= 900 ? [$("live").offsetWidth, 0] : [0, $("live").offsetHeight] });
  r.clock = setInterval(panel, 100);
  try {
    const res = await fetch("/api/live", { method: "POST", signal: r.stop.signal, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lat: at.lat, lon: at.lng, day: $("day").value, size_m: size }) });
    if (!res.ok) { const d = (await res.json().catch(() => ({}))).detail; throw new Error(typeof d === "string" ? d : "Pick a field in India and a day up to today."); }
    await listen(r, res);
    if (r === run && !r.answer && !r.error) fail(r, "The connection dropped. Tap again.");
    if (r === run && r.ask) await trip(r);
    if (r.answer && !r.route) lost(r);
  } catch (e) {
    if (r !== run) return;
    r.answer ? lost(r) : fail(r, e instanceof TypeError ? "Offline" : e.message);      // an answer stands without a route
  }
  clearInterval(r.clock);
  if (r === run) panel();
}
function lost(r, problem = "The connection dropped. Tap again for a route.") { r.begun = {}; r.layers[4] = { state: "failed" }; r.route = { problem }; }

// Layer 4: the browser reads the roads, because the public road server does not answer cloud servers, and the planner
// gets them together with the flood map. Roads of a place are kept, so a new date or size does not ask again.
const roads = new Map(), pause = (t) => new Promise((done) => setTimeout(done, t));
async function trip(r) {
  const now = () => performance.now() - r.ask.from, place = r.at.lat + "," + r.at.lng;
  const begin = (name) => { const at = now(); take(r, { type: "begin", layer: 4, name, at }); panel(); return (more) => take(r, { type: "step", layer: 4, name, at, ms: now() - at, wait: 0, ...more }); };
  try {
    if (!roads.has(place)) {
      const done = begin("Roads"), t = now();
      const ask = () => fetch("https://overpass-api.de/api/interpreter", { method: "POST", body: new URLSearchParams({ data: r.ask.query }), signal: AbortSignal.any([r.stop.signal, AbortSignal.timeout(15000)]) });
      let res = await ask();
      if (res.status === 429 || res.status === 504) { await pause(2000); res = await ask(); }
      const wait = now() - t, found = res.ok ? await res.json() : { remark: "busy" };
      if (found.remark) { if (r === run) lost(r, "The road map is busy. Tap again for a route."); return; }
      roads.set(place, found.elements.map((x) => x.type === "node" ? { type: "node", id: x.id, lon: x.lon, lat: x.lat } : { type: "way", id: x.id, nodes: x.nodes, tags: { highway: x.tags.highway } }));
      done({ wait });
    }
    const done = begin("Plan");
    const res = await fetch("/api/route", { method: "POST", signal: r.stop.signal, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lat: r.at.lat, lon: r.at.lng, grid: r.ask.grid, elements: roads.get(place) }) });
    if (!res.ok) { if (r === run) lost(r, "No route this time. Tap again."); return; }
    const plan = await res.json();
    if (r !== run) return;
    done({ wait: Math.max(0, now() - r.begun.Plan.at - plan.ms) });
    take(r, { type: "layer", n: 4, state: "done", at: now() });
    take(r, plan);
  } catch { if (r === run && !r.stop.signal.aborted) lost(r, "The road map did not answer. Tap again for a route."); }
}

// Layer 4 on the map: every square's call, the roads the flood map closes, the drive and its stops in order
function drive(e) {
  const still = { interactive: false }, line = (at, color, weight) => L.polyline(at, { color, weight, ...still }).addTo(drawn);
  for (const u of e.units) L.polygon(u.ring, { color: COLOR[u.call], weight: 2, fill: false, ...still }).addTo(drawn);
  if (e.note) return run.field.bringToFront();
  line(e.closed, "#fff", 6); line(e.closed, "#e6003d", 3);
  if (e.line.length) { line(e.line, "#fff", 7); line(e.line, "#111", 4); }
  const mark = (at, className, html, size) => L.marker(at, { ...still, keyboard: false, icon: L.divIcon({ className, html, iconSize: [size, size] }) }).addTo(drawn);
  mark(e.start, "start", "", 18);
  e.stops.forEach((s, i) => mark([s.lat, s.lon], "stop r0", String(i + 1), 24));
  run.field.bringToFront();
}

function overlay(e) {
  run.over?.remove();
  run.over = L.imageOverlay(e.picture, e.bounds, { interactive: false }).addTo(drawn);
  run.field.bringToFront();
}

// ---- live: the panel. Its layout is fixed in index.html; these fill it in
function panel() {
  if (area !== "live") return;
  const r = run ?? warm, now = performance.now(), a = r.answer, kind = a?.call === "above" ? "wet" : "dry";
  const hint = map.getZoom() < FIELD_ZOOM - 2 ? "Tap a place" : "Tap a field", key = r.error ?? a?.receipt ?? (run ? "run" : hint);
  if ($("head").dataset.key !== key) {
    $("head").dataset.key = key;
    $("head").className = "row" + (a ? " " + kind : "");
    $("head").replaceChildren(...(r.error || !run ? [el("span", { className: "say" }, r.error ?? hint)]
      : a ? [icon(kind), el("span", { className: "big call" }, kind === "wet" ? "Flooded" : "Not flooded"), el("span", { className: "say" }, pct(a.share) + " under water, " + sure(a.p_right))]
      : [el("span", { className: "big", id: "timer" })]),
      ...(run ? [el("button", { "aria-label": "Close", onclick: () => { stopLive(); drawn.clearLayers(); zoomed(); } }, icon("close"))] : []));
  }
  if ($("timer")) $("timer").textContent = ms(now - r.start);

  const end = Math.max(1, ...r.steps.map((s) => s.at + s.ms), ...Object.values(r.begun).map((s) => s.at + now - s.since));
  LAYERS.forEach((name, n) => {
    const l = r.layers[n] ?? { state: "wait" }, time = l.state === "on" ? ms(now - l.since) : l.ms !== undefined ? ms(l.ms) : "";
    stages[n].className = cards[n].className = l.state;
    stages[n].setAttribute("aria-label", name + ", " + { wait: "waiting", on: "running", done: "done in " + time, failed: "stopped" }[l.state]);
    stages[n].querySelector("span").textContent = time;
    bars(cards[n].querySelector(".bars"), [...r.steps, ...Object.values(r.begun)].filter((s) => s.layer === n).sort((x, y) => x.at - y.at), end, now);
  });
  for (const tile of document.querySelectorAll(".tile")) {
    const e = r.images[tile.dataset.image], img = tile.querySelector("img");
    tile.disabled = !e; tile.setAttribute("aria-pressed", r.picked === tile.dataset.image);
    img.hidden = !e; if (e && img.src !== e.picture) img.src = e.picture;
  }
  if (r.drawn === (r.drawn = Object.keys(r.images).length + "|" + r.picked + "|" + !!a + "|" + !!r.route)) return;    // the rest changes only with new events
  const [data, flood] = document.querySelectorAll(".figures"), e = r.images[r.picked];
  data.replaceChildren(...(e && e.name !== "Flood" ? facts(e) : []));
  flood.replaceChildren(...(e?.name === "Flood" ? facts(e) : []));
  histogram(r.images.Flood?.histogram);
  curve(a);
  shift(r.route);
  totals(r);
}

const tile = (name) => el("button", { className: "tile", "data-image": name, "aria-label": name + " image and figures", disabled: true,
  onclick: () => { run.picked = run.picked === name ? null : name; overlay(run.images[name]); panel(); } }, el("img", { alt: "", hidden: true }), el("span", {}, name));

function bars(box, steps, end, now) {
  const bit = (cls, from, to) => { const i = el("i", { className: cls }); i.style.left = `min(${100 * from / end}%, calc(100% - 2px))`; i.style.width = 100 * Math.max(to - from, 0) / end + "%"; return i; };
  box.replaceChildren(...steps.flatMap((s) => {
    const over = s.type === "step", track = !over ? [bit("w", s.at, s.at + now - s.since)] : s.wait ? [bit("w", s.at, s.at + s.wait), bit("d", s.at + s.wait, s.at + s.ms)] : [bit("c", s.at, s.at + s.ms)];
    return [el("b", {}, s.name), el("span", { className: "track", title: s.note ?? "" }, ...track),
      el("span", { className: "n", title: "First byte" }, over && s.wait ? ms(s.wait) : ""), el("span", { className: "n", title: "Total" }, over ? ms(s.ms) : "")];
  }));
}

function shape(tag, props) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(props)) node.setAttribute(k, v);
  return node;
}
function chart(id, label, width, height, ...marks) {
  const svg = shape("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": label });
  svg.append(...marks);
  $(id).replaceChildren(svg);
}
const word = (x, y, text, anchor = "middle") => { const t = shape("text", { x, y, "text-anchor": anchor }); t.textContent = text; return t; };

// Layer 2: how bright the pixels are, and the line below which they count as water
function histogram(h) {
  const W = 300, H = 118, base = 100;
  if (!h) return chart("histogram", "Brightness, not measured yet", W, H, shape("path", { d: `M0 ${base}H${W}`, class: "axis" }));
  const top = Math.max(...h.counts), w = W / h.counts.length, x = (db) => W * (db - h.low) / (h.high - h.low);
  const at = Math.min(Math.max(x(h.line), 0), W);
  chart("histogram", `Brightness of the pixels, ${h.low} to ${h.high} decibels. Darker than ${h.line} counts as water.`, W, H,
    ...h.counts.map((n, i) => { const db = h.low + (i + 0.5) * (h.high - h.low) / h.counts.length, b = shape("rect", { x: i * w + 0.5, width: w - 1, y: base - 80 * n / top, height: 80 * n / top, class: db < h.line ? "water" : "land" });
      b.append(shape("title", {})); b.firstChild.textContent = db.toFixed(1) + " dB, " + n.toLocaleString() + " pixels"; return b; }),
    shape("path", { d: `M0 ${base}H${W}`, class: "axis" }), shape("path", { d: `M${at} 12V${base}`, class: "line" }),
    word(at, 9, h.line.toFixed(1) + " dB", at < 40 ? "start" : at > W - 40 ? "end" : "middle"), word(0, H - 4, "dark", "start"), word(W, H - 4, "bright", "end"));
}

// Layer 3: where the true share probably is. The coloured area past the line is the chance of being over it
function curve(a) {
  const W = 420, H = 100, base = 80, tau = a?.tau ?? 0.25, x = (s) => 8 + (W - 16) * s;
  const frame = [shape("path", { d: `M${x(0)} ${base}H${x(1)}`, class: "axis" }), shape("path", { d: `M${x(tau)} 4V${base}`, class: "line" }),
    word(x(0), H - 4, "0%", "start"), word(x(tau), H - 4, pct(tau)), word(x(1), H - 4, "100%", "end")];
  if (!a) return chart("curve", "Not estimated yet", W, H, ...frame);
  const y = (s) => base - 70 * Math.exp(-0.5 * ((s - a.share) / a.sd) ** 2);
  const part = (from, to, cls) => shape("path", { class: cls, d: `M${x(from)} ${base}` + Array.from({ length: 41 }, (_, i) => { const s = from + (to - from) * i / 40; return `L${x(s).toFixed(1)} ${y(s).toFixed(1)}`; }).join("") + `L${x(to)} ${base}Z` });
  chart("curve", `${pct(a.share)} flooded, likely ${pct(a.low)} to ${pct(a.high)}. The line is at ${pct(tau)}.`, W, H,
    part(0, tau, "under"), part(tau, 1, "over"), ...frame, shape("circle", { cx: x(a.share), cy: base, r: 5, class: "dot" }));
}

// Layer 4: the officer's day. Each block is a stop, the gaps are driving
function shift(e) {
  const W = 420, H = 46, ok = e && !e.problem && !e.note, day = ok ? e.day : 240, x = (m) => W * m / day;
  $("lines").hidden = $("trip").hidden = !ok;
  if (e && !ok) return $("shift").replaceChildren(el("p", {}, e.problem ?? e.note));
  chart("shift", ok ? `${e.stops.length} stops in ${e.minutes} minutes, ${e.drive} of them driving` : "Not planned yet", W, H, shape("rect", { x: 0, y: 0, width: W, height: 26, class: "axis" }),
    ...(ok ? e.stops : []).flatMap((s, i) => { const t = word(x(s.minute + e.visit / 2), 17, i + 1); t.setAttribute("class", "no"); return [shape("rect", { x: x(s.minute), y: 0, width: x(e.visit), height: 26 }), t]; }),
    word(0, H - 4, "0", "start"), word(W / 2, H - 4, day / 120 + " h"), word(W, H - 4, day / 60 + " h", "end"));
  if (ok) $("trip").replaceChildren(...table([["Stops", e.stops.length], ["Squares in doubt", e.doubt + " of " + e.units.length], ["Field checks", e.checks], ["Driving", e.drive + " min"],
    ["Roads flooded", e.closed_km + " of " + e.road_km + " km"], ["In doubt, out of reach", e.cut_off], ["Flooded roads the usual route hits", e.usual_blocked],
    ["Wrong calls expected now", e.wrong_before.toFixed(1)], ["After the checks", e.wrong_after.toFixed(1)]]));
}

const figure = ([k, v]) => el("div", {}, el("dt", {}, k), el("dd", {}, String(v)));
function table(cells) {
  const f = cells.filter(([, v]) => v !== undefined && v !== null).map(figure);
  while (f.length % 3) f.push(el("div", {}));
  return f;
}

function facts(e) {
  const read = e.width ? [["Full image", e.width.toLocaleString() + " \u00d7 " + e.height.toLocaleString() + " px"], ["Megapixels", e.megapixels.toLocaleString()],
    ["File", e.file_mb >= 1000 ? (e.file_mb / 1000).toFixed(2) + " GB" : Math.round(e.file_mb) + " MB"],
    ["Read", mb(e.read_kb) + " (" + (100 * e.read_kb * 1.024 / 1000 / e.file_mb).toFixed(2) + "%)"], ["Tiles", e.tiles_read + " of " + e.tiles_total.toLocaleString()], ["Window", e.cols + " \u00d7 " + e.rows + " px"],
    ["Header first byte", ms(e.header_wait_ms)], ["Tile first byte", ms(e.tile_wait_ms)], ["All tiles", ms(e.tiles_ms)],
    ["Decode", ms(e.decode_ms)], ["Decode speed", Math.round(e.tiles_read * e.tile * e.tile / 1000 / Math.max(e.decode_ms, .1)) + " MP/s"], ["Depth", e.bits + " bit"]]
    : [["Size", e.cols + " \u00d7 " + e.rows + " px"], ["Water line", e.histogram.line.toFixed(1) + " dB"], ["Line", e.histogram.source]];
  return [el("dl", { className: "facts" }, ...table([...read, ["Pixel", e.pixel_m + " m"], ["Usable", pct(e.valid)], ["Smoothness", e.looks && e.looks + " looks"],
    ["Brightness", e.db_mid !== undefined ? e.db_mid + " dB" : null], ["Range", e.db_low !== undefined ? e.db_low + " to " + e.db_high + " dB" : null], ["Cropland", e.cropland !== undefined ? pct(e.cropland) : null],
    ["Taken", e.name === "Cropland" ? "2021" : day(e.taken)], ["Source", e.platform], ["Orbit", e.orbit]])), el("p", { className: "id" }, e.id + " " + e.crs)];
}

function totals(r) {
  const a = r.answer, all = Object.values(r.images), sum = (k) => all.reduce((s, e) => s + (e[k] || 0), 0);
  $("totals").hidden = !a; $("receipt").textContent = a ? "Receipt " + a.receipt : "";
  if (a) $("totals").replaceChildren(...table([["Answer in", ms(r.total)], ["Your first byte", ms(r.first)], ["Server", ms(a.ms) + " " + r.region],
    ["Data read", mb(sum("read_kb"))], ["Data available", (sum("file_mb") / 1000).toFixed(1) + " GB"], [a.cropland_only ? "Cropland" : "All land", a.hectares + " ha"],
    ["Image taken", day(a.after)], ["Compared with", day(a.before)], ["Likely", pct(a.low) + " to " + pct(a.high)]]));
}

function choose(id) {
  const before = chosen;
  chosen = id; group = null;
  for (const i of [before, id]) if (i && boxes[i]) boxes[i].setStyle(style(unit(i)));
  if (id) boxes[id].bringToFront();
  sheet();
  if (id) map.fitBounds(shapes.units[id], { maxZoom: area === "india" ? 14 : 13, paddingBottomRight: [0, $("sheet").offsetHeight] });
}

function gauge(u, kind) {
  const mark = (cls, from, to) => { const i = el("i", { className: cls }); i.style.left = 100 * from + "%"; if (to !== undefined) i.style.width = 100 * (to - from) + "%"; return i; };
  const tau = today.tau, label = el("small", {}, pct(tau)); label.style.left = pct(tau);
  return el("div", { className: "gauge " + kind, role: "img", "aria-label": pct(u.share) + " flooded, likely " + pct(u.low) + " to " + pct(u.high) + ". The line is at " + pct(tau) + "." },
    mark("range", u.low, u.high), mark("share", u.share), mark("line", tau), label);
}

function sheet() {
  if (area === "live") return;
  const box = $("sheet");
  box.hidden = !chosen;
  if (!chosen) return;
  const u = unit(chosen), stop = stopOf(chosen), kind = u.call === "above" ? "wet" : "dry";
  const at = L.latLngBounds(shapes.units[chosen]).getCenter();
  const parts = [
    el("div", { className: "row " + kind }, icon(kind), el("span", { className: "big" }, pct(u.share)), el("span", { title: u.evidence + ". Receipt " + u.receipt }, sure(u.p_right)),
      el("a", { className: "icon", href: "https://www.google.com/maps/dir/?api=1&destination=" + at.lat + "," + at.lng, target: "_blank", rel: "noopener noreferrer", "aria-label": "Directions" }, icon("go")),
      el("button", { "aria-label": "Close", onclick: () => choose(null) }, icon("close"))),
    gauge(u, kind)];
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
  stopLive();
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

$("area").onclick = (e) => { if (!e.target.dataset.area) return; stopLive(); $("sheet").hidden = true; if (chosen) choose(null); say(""); area = e.target.dataset.area; store("view", area); draw(true); };
for (const b of document.querySelectorAll("[data-size]")) b.onclick = () => { store("size", Number(b.dataset.size)); sizes(); if (run) analyse(run.at); };
const sizes = () => { for (const b of document.querySelectorAll("[data-size]")) b.setAttribute("aria-pressed", Number(b.dataset.size) === load("size", 1000)); };
sizes();
$("day").value = $("day").max = new Date(Date.now() + 330 * 60000).toISOString().slice(0, 10);     // today in India
$("day").onchange = () => { if (run && $("day").value && $("day").checkValidity()) analyse(run.at); };
$("shots").append(...IMAGES.map(tile)); $("flood").append(tile("Flood"));
for (const [n, b] of stages.entries()) b.onclick = () => cards[n].scrollIntoView({ block: "start" });
map.on("click", (e) => { if (area !== "live" || !today) return; if (map.getZoom() < FIELD_ZOOM - 2) map.setView(e.latlng, FIELD_ZOOM); else analyse(e.latlng); });
$("outbox").onclick = signIn;
$("least").onclick = () => { const l = today.units.filter((u) => u.area === area); choose(l[(l.findIndex((u) => u.id === chosen) + 1) % l.length].id); };
$("locate").onclick = () => {
  const on = $("locate").getAttribute("aria-pressed") !== "true";
  $("locate").setAttribute("aria-pressed", on);
  if (on) map.locate({ watch: true, enableHighAccuracy: true }); else { map.stopLocate(); me.remove(); place = null; }
};
map.on("locationfound", (e) => { if (!place) area === "live" ? map.setView(e.latlng, FIELD_ZOOM) : map.panTo(e.latlng); place = e.latlng; me.setLatLng(place).addTo(map); });
map.on("locationerror", () => { say("No location"); map.stopLocate(); me.remove(); place = null; $("locate").setAttribute("aria-pressed", false); });
map.on("zoomend", zoomed);
addEventListener("online", async () => { await refresh(); changed(); send(); });
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
prepare();
refresh().then(() => { if (!today || !shapes) return; draw(true); changed(); send(); });
