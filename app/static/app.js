"use strict";
// One map. Tap a field to see whether it is flooded and the drive to check it; tap a stop to record what is there.
// Checks stay in this phone's storage. Nothing about them is sent anywhere.
const $ = (id) => document.getElementById(id);
const load = (key, fallback) => JSON.parse(localStorage.getItem(key) ?? JSON.stringify(fallback));
const store = (key, value) => localStorage.setItem(key, JSON.stringify(value));
const say = (text) => { $("status").textContent = text; };
const pct = (x) => Math.round(100 * x) + "%";
const sure = (p) => Math.min(99, Math.round(100 * p)) + "% sure";       // an estimate is never certain
const COLOR = { above: "#0a58ca", below: "#d97700" };
const INDIA = [[8, 69], [34, 96]], FIELD_ZOOM = 14;
let run = null;                             // the analysis on screen
let place = null;                           // this phone's position, while the location button is on

const map = L.map("map", { zoomControl: false, attributionControl: false, zoomSnap: 0.25 });
L.control.attribution({ prefix: false }).addTo(map);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 17, className: "streets", attribution: "© OpenStreetMap contributors" }).addTo(map);
const satellite = L.tileLayer("https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2025_3857/default/g/{z}/{y}/{x}.jpg", { maxZoom: 17, maxNativeZoom: 14,
  attribution: "Sentinel-2 cloudless (s2maps.eu) by EOX, contains modified Copernicus Sentinel data 2025. Roads: OpenFreeMap © OpenMapTiles" });
const drawn = L.layerGroup().addTo(map);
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

const past = () => innerWidth >= 900 ? [$("live").offsetWidth, 0] : [0, $("live").offsetHeight];      // the part of the map the panel covers
function zoomed() {
  map.getZoom() >= FIELD_ZOOM - 2 ? satellite.addTo(map) : satellite.remove();
  if (!run) panel();
}

// ---- live: tap a field, watch the satellite images arrive
function ms(x) { return x >= 1000 ? (x / 1000).toFixed(1) + " s" : Math.round(x) + " ms"; }
const mb = (kb) => kb >= 1024 ? (kb / 1024).toFixed(1) + " MB" : Math.round(kb) + " KB";
const day = (iso) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

const planting = (a) => a.call === "above" && a.cropland_only && [5, 6, 7].includes(new Date(a.after).getUTCMonth());     // June to August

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
  $("coords").value = at.lat.toFixed(5) + ", " + at.lng.toFixed(5);
  say(""); document.body.classList.add("open"); panel(); $("live").scrollTop = 0;
  map.fitBounds(L.latLng(at).toBounds(5300), { paddingBottomRight: past() });
  r.clock = setInterval(panel, 100);
  try {
    const res = await fetch("/api/live", { method: "POST", signal: r.stop.signal, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lat: at.lat, lon: at.lng, day: $("day").value, size_m: size }) });
    if (!res.ok) { const d = (await res.json().catch(() => ({}))).detail; throw new Error(typeof d === "string" ? d : "Pick a field in India and a day up to today."); }
    await listen(r, res);
    if (r === run && !r.answer && !r.error) fail(r, "The connection dropped. Tap again.");
    if (r.answer && !r.route) lost(r);
  } catch (e) {
    if (r !== run) return;
    r.answer ? lost(r) : fail(r, e instanceof TypeError ? "Offline" : e.message);      // an answer stands without a route
  }
  clearInterval(r.clock);
  if (r === run) panel();
}
function lost(r) { r.begun = {}; r.layers[4] = { state: "failed" }; r.route = { problem: "The connection dropped. Tap again for a route." }; }

// Layer 4 on the map: every square's call, the roads the flood map closes, the drive and its stops in order
function drive(e) {
  const still = { interactive: false }, line = (at, color, weight) => L.polyline(at, { color, weight, ...still }).addTo(drawn);
  run.squares = e.units.map((u) => L.polygon(u.ring, { color: COLOR[u.call], weight: 2, fill: false, ...still }).addTo(drawn));
  if (e.note) return run.field.bringToFront();
  line(e.closed, "#fff", 6); line(e.closed, "#e6003d", 3);
  if (e.line.length) { line(e.line, "#fff", 7); line(e.line, "#111", 4); }
  const mark = (at, more, className, html, size) => L.marker(at, { ...more, icon: L.divIcon({ className, html, iconSize: [size, size] }) }).addTo(drawn);
  mark(e.start, { ...still, keyboard: false }, "start", "", 18);
  run.marks = e.stops.map((s, i) => mark(s.at, { alt: "Stop " + (i + 1) }, "stop", String(i + 1), 28).on("click", () => choose(i)));
  visits();
  run.field.bringToFront();
}

function overlay(e) {
  run.over?.remove();
  run.over = L.imageOverlay(e.picture, e.bounds, { interactive: false }).addTo(drawn);
  run.field.bringToFront();
}

// ---- live: the panel. Its layout is fixed in index.html; these fill it in
function panel() {
  const r = run ?? warm, now = performance.now(), a = r.answer, kind = a?.call === "above" ? "wet" : "dry";
  const hint = map.getZoom() < FIELD_ZOOM - 2 ? "Tap a place" : "Tap a field", key = r.error ?? a?.receipt ?? (run ? "run" : hint);
  if ($("head").dataset.key !== key) {
    $("head").dataset.key = key;
    $("head").className = "row" + (a ? " " + kind : "");
    $("head").replaceChildren(...(r.error || !run ? [el("span", { className: "say" }, r.error ?? hint)]
      : a ? [icon(kind), el("span", { className: "big call" }, kind === "wet" ? "Flooded" : "Not flooded"), el("span", { className: "say" }, pct(a.share) + " of " + (a.cropland_only ? "the crops" : "all land, no crops here,") + " under water on " + day(a.after) + ", " + sure(a.p_right) + (planting(a) ? ". May be water for planting" : ""))]
      : [el("span", { className: "big", id: "timer" })]),
      ...(run ? [el("button", { "aria-label": "Close", onclick: () => { stopLive(); store("last", null); drawn.clearLayers(); zoomed(); } }, icon("close"))] : []));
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
  if (!ok) $("check").hidden = true;
  $("lines").hidden = !(ok || e?.units?.length); $("trip").hidden = !ok;
  $("lines").classList.toggle("calls", !ok);
  if (e && !ok) return $("shift").replaceChildren(el("p", {}, e.problem ?? e.note));
  chart("shift", ok ? `${e.stops.length} stops in ${e.minutes} minutes, ${e.drive} of them driving` : "Not planned yet", W, H, shape("rect", { x: 0, y: 0, width: W, height: 26, class: "axis" }),
    ...(ok ? e.stops : []).flatMap((s, i) => { const t = word(x(s.minute + e.visit / 2), 17, i + 1); t.setAttribute("class", "no"); return [shape("rect", { x: x(s.minute), y: 0, width: x(e.visit), height: 26 }), t]; }),
    word(0, H - 4, "0", "start"), word(W / 2, H - 4, day / 120 + " h"), word(W, H - 4, day / 60 + " h", "end"));
  if (ok) $("trip").replaceChildren(...table([["Stops", e.stops.length], ["Squares in doubt", e.doubt + " of " + e.units.length], ["Checks made", e.stops.reduce((n, s) => n + made(s).length, 0) + " of " + e.checks], ["Driving", e.drive + " min"],
    ["Roads flooded", e.closed_km + " of " + e.road_km + " km"], ["In doubt, out of reach", e.cut_off], ["Flooded roads a dry-map route hits", e.usual_blocked],
    ["Squares likely called wrong", e.wrong_before.toFixed(1)], ["After the checks", e.wrong_after.toFixed(1)]]));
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

// ---- field checks: an officer at a stop says what each plot is. The map's call stands until enough are in
const spot = () => [run.answer.inputs.after, run.at.lat, run.at.lng].join("|");       // the same place and image give the same squares
const made = (s) => load("checks", {})[spot()]?.[s.unit] ?? [];
const count = (s, h, wet) => made(s).filter((c) => c.h === h && (!wet || c.flooded)).length;

// The same update as tool.estimate: each map group's flooded rate, pulled towards the map's own rate
function estimate(W, f, k, n, m) {
  const p = [0, 1].map((h) => (k[h] + m * f[h]) / (n[h] + m));
  return [W[0] * p[0] + W[1] * p[1], Math.max(Math.sqrt([0, 1].reduce((v, h) => v + W[h] ** 2 * p[h] * (1 - p[h]) / (n[h] + m + 1), 0)), 1e-3)];
}
function above(z) {                          // the normal curve's share below z (Abramowitz and Stegun 7.1.26)
  const x = Math.abs(z) / Math.SQRT2, t = 1 / (1 + 0.3275911 * x);
  const tail = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429)))) * Math.exp(-x * x) / 2;
  return z > 0 ? 1 - tail : tail;
}
function verdict(s) {
  const { units, enough, m } = run.route, u = units[s.unit], tau = run.answer.tau;
  if (made(s).length < enough) return { call: u.call, share: u.share, p: u.p_right };
  const [share, sd] = estimate(s.W, s.f, [count(s, 0, true), count(s, 1, true)], [count(s, 0), count(s, 1)], m), p = above((share - tau) / sd);
  return share > tau ? { call: "above", share, p } : { call: "below", share, p: 1 - p };
}

function visits() {                          // squares and stop marks follow the checks
  run.route.stops.forEach((s, i) => {
    run.squares[s.unit].setStyle({ color: COLOR[verdict(s).call], weight: i === run.chosen ? 6 : 2 });
    const mark = run.marks[i].getElement();
    mark.classList.toggle("finished", made(s).length >= run.route.enough);
    mark.classList.toggle("open", i === run.chosen);
  });
}

function choose(i) {
  run.chosen = i; run.group = 1;
  visits(); check();
  $("check").scrollIntoView({ block: "center" });
}

function check() {
  const s = run.route.stops[run.chosen], v = verdict(s), kind = v.call === "above" ? "wet" : "dry", planned = [s.dry, s.flooded], left = (h) => planned[h] - count(s, h);
  if (left(run.group) <= 0) run.group = left(1) > 0 ? 1 : 0;
  const full = left(run.group) <= 0;
  const dots = [1, 0].flatMap((h) => Array.from({ length: planned[h] }, (_, i) => {
    const done = made(s).filter((c) => c.h === h)[i];
    return el("button", { className: (h ? "wet" : "dry") + (done ? " done " + (done.flooded ? "found-wet" : "found-dry") : ""), disabled: !!done, "aria-pressed": !full && h === run.group && i === count(s, h),
      "aria-label": "Plot the map shows " + (h ? "flooded" : "dry") + (done ? ", found " + (done.flooded ? "wet" : "dry") : ""), onclick: () => { run.group = h; check(); } });
  }));
  const answer = (flooded) => el("button", { className: flooded ? "wet" : "dry", disabled: full, onclick: () => record(s, [...made(s), { h: run.group, flooded, at: new Date().toISOString(), ...(place && { lat: place.lat, lng: place.lng }) }]) },
    icon(flooded ? "wet" : "dry"), flooded ? "Wet" : "Dry");
  $("check").hidden = false;
  $("check").replaceChildren(
    el("div", { className: "row " + kind }, el("span", { className: "stop" }, String(run.chosen + 1)), el("span", { className: "say" }, (kind === "wet" ? "Flooded, " : "Not flooded, ") + pct(v.share) + " under water, " + sure(v.p)),
      el("a", { className: "icon", href: "https://www.google.com/maps/dir/?api=1&destination=" + s.at, target: "_blank", rel: "noopener noreferrer", "aria-label": "Directions" }, icon("go")),
      el("button", { "aria-label": "Close stop", onclick: () => { run.chosen = undefined; $("check").hidden = true; visits(); } }, icon("close"))),
    el("p", {}, made(s).length + " of " + run.route.enough + " checks. " + (made(s).length < run.route.enough ? "Until then this is the map's call" : "Map and checks together")),
    el("div", { className: "row dots" }, ...dots),
    el("div", { className: "row answer" }, answer(true), answer(false),
      ...(made(s).length ? [el("button", { className: "undo", "aria-label": "Undo last check", onclick: () => record(s, made(s).slice(0, -1)) }, icon("undo"))] : [])));
}

function record(s, list) {
  const all = load("checks", {});
  (all[spot()] ??= {})[s.unit] = list;
  store("checks", all);
  store("last", { at: run.at, day: $("day").value, size: load("size", 1000) });       // so a reload brings this route back
  visits(); check(); shift(run.route);
  $("heard").textContent = made(s).length + " checks at stop " + (run.chosen + 1);
}

for (const b of document.querySelectorAll("[data-size]")) b.onclick = () => { store("size", Number(b.dataset.size)); sizes(); if (run) analyse(run.at); };
const sizes = () => { for (const b of document.querySelectorAll("[data-size]")) b.setAttribute("aria-pressed", Number(b.dataset.size) === load("size", 1000)); };
sizes();
$("day").value = $("day").max = new Date(Date.now() + 330 * 60000).toISOString().slice(0, 10);     // today in India
$("day").onchange = () => { if (run && $("day").value && $("day").checkValidity()) analyse(run.at); };
$("shots").append(...IMAGES.map(tile)); $("flood").append(tile("Flood"));
for (const [n, b] of stages.entries()) b.onclick = () => cards[n].scrollIntoView({ block: "start" });
map.on("click", (e) => { if (map.getZoom() < FIELD_ZOOM - 2) map.setView(e.latlng, FIELD_ZOOM); else analyse(e.latlng); });
// Coordinates as Google Maps copies them, or a Google Maps link with them in it
$("where").onsubmit = (e) => {
  e.preventDefault();
  const text = $("coords").value, at = text.match(/!3d(-?[\d.]+)!4d(-?[\d.]+)/) ??       // a link's own place; its @ part is only the middle of the screen
    text.match(/(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)/);
  if (!at) return say("Type latitude, longitude");
  $("coords").blur();
  analyse(L.latLng(+at[1], +at[2]));
};
$("globe").onclick = () => {
  const c = run?.at ?? map.getCenter(), at = c.lat.toFixed(5) + "," + c.lng.toFixed(5);
  window.open("https://www.google.com/maps/" + (run ? "search/?api=1&query=" + at : "@" + at + "," + Math.round(map.getZoom()) + "z"), "_blank", "noopener");
};
$("locate").onclick = () => {
  const on = $("locate").getAttribute("aria-pressed") !== "true";
  $("locate").setAttribute("aria-pressed", on);
  if (on) map.locate({ watch: true, enableHighAccuracy: true }); else { map.stopLocate(); me.remove(); place = null; }
};
map.on("locationfound", (e) => { if (!place && !run) map.setView(e.latlng, FIELD_ZOOM); place = e.latlng; me.setLatLng(place).addTo(map); });
map.on("locationerror", () => { say("No location"); map.stopLocate(); me.remove(); place = null; $("locate").setAttribute("aria-pressed", false); });
map.on("zoomend", zoomed);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
prepare();
map.fitBounds(INDIA, { paddingBottomRight: past() });
// ponytail: bringing a route back needs a connection. Save the whole plan if officers must reload it offline
const last = load("last", null);
if (last) { $("day").value = last.day; store("size", last.size); sizes(); analyse(L.latLng(last.at)); }
