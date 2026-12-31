"""Live analysis of any field: find the newest radar image, read only the tiles over the field, map the water, answer.

    for event in analyse(lat, lon, day, size_m): ...

Every event is a plain dict and carries real, measured timings:

    layer   a layer started or finished: n (0 start, 1 data, 2 map, 3 estimate, 4 route), state, at (ms since the start)
    begin   a step started: name, layer, at
    step    the same step finished, one bar on the timeline: wait (ms to the first byte), ms (total), kb, note
    image   one satellite image: its size, what was read, quality figures, and sometimes a picture to lay on the map
    answer  the call for the field
    route   the day's drive around it, or a problem in words. It comes last and never holds up the answer
    error   what went wrong, in words a person can act on

The flood rule is layer 2's predictor 1 (`water.py`, a copy of notebooks/paddybird/water.py) with a before
image from March or April on the same orbit. It is radar only and is not the full layer 2 model.

The images are cloud-optimised GeoTIFFs of up to 2 GB. A header read of 64 KB says where each tile is, then only
the tiles over the field are fetched.
"""
import base64
import io
import json
import logging
import math
import queue
import struct
import threading
import time
import warnings
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
import numpy as np
from PIL import Image
from pyproj import Transformer
from scipy import ndimage  # noqa: F401  water.py needs it on first use, so load it while getting ready

import route
import tool
import water

PC = "https://planetarycomputer.microsoft.com/api"
WORLDCOVER = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_{}_Map.tif"
HOSTS = (".blob.core.windows.net", "esa-worldcover.s3.eu-central-1.amazonaws.com")   # the only places images may come from
PIXEL, SIDE = 10, 512                  # 10 m pixels, 512 across: 5.12 km around the field for the water threshold
HEAD = 65536
TAU = 0.25
ROADS = "https://overpass-api.de/api/interpreter"        # OpenStreetMap, the same source as layer 1
# which layer of docs/LAYERS.md each step belongs to. 0 is getting ready, which is not a layer
LAYER = {"Engine": 0, "Catalogue": 0, "Access": 0, "Find latest": 1, "Find dry season": 1, "Line up": 1, "After VV": 1, "After VH": 1,
         "Before VV": 1, "Before VH": 1, "Cropland": 1, "Decibels": 1, "Find water": 2, "Draw": 2, "Answer": 3, "Roads": 4, "Plan": 4}
# Root mean square error of the flooded share from this radar-only rule against hand labels, on the training and
# validation events only: 268 squares of 1.28 km (wrong call on 7.5%) and 170 of 500 m (9.4%). Those labels have no
# before image, so what the before and after comparison adds has not been measured.
def share_sd(size_m):
    return 0.133 if size_m >= 1000 else 0.158


logging.getLogger("httpx").setLevel(logging.WARNING)      # its info lines would log which field each person looked at
http = httpx.Client(timeout=httpx.Timeout(20, connect=8), limits=httpx.Limits(max_connections=40, max_keepalive_connections=40, keepalive_expiry=60),
                    transport=httpx.HTTPTransport(retries=2, limits=httpx.Limits(max_connections=40, max_keepalive_connections=40, keepalive_expiry=60)))
_token = {"value": "", "until": 0.0}
_token_lock = threading.Lock()


class Problem(Exception):
    """A failure to show to the person as it is."""


def fetch(method, url, **kw):
    """Returns (body, response, seconds to the first byte, seconds in all)."""
    t = time.perf_counter()
    with http.stream(method, url, **kw) as r:
        first = time.perf_counter() - t
        body = r.read()
    r.raise_for_status()
    return body, r, first, time.perf_counter() - t


# ---------------------------------------------------------------- GeoTIFF
_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 11: 4, 12: 8, 16: 8}
_CODE = {1: "B", 3: "H", 4: "I", 11: "f", 12: "d", 16: "Q"}


def tiff_tags(b):
    """Tags of the first (full size) image in a little-endian TIFF or BigTIFF header."""
    if b[:2] != b"II":
        raise Problem("This image uses a layout the app cannot read.")
    big = struct.unpack_from("<H", b, 2)[0] == 43
    at = struct.unpack_from("<Q" if big else "<I", b, 8 if big else 4)[0]
    n = struct.unpack_from("<Q" if big else "<H", b, at)[0]
    at += 8 if big else 2
    entry, room = ("<HHQ", 8) if big else ("<HHI", 4)
    tags = {}
    for _ in range(n):
        tag, kind, count = struct.unpack_from(entry, b, at)
        value = at + struct.calcsize(entry)
        at = value + room
        if kind not in _CODE:
            continue
        if _SIZE[kind] * count > room:
            value = struct.unpack_from("<Q" if big else "<I", b, value)[0]
        tags[tag] = struct.unpack_from(f"<{count}{_CODE[kind]}", b, value)
    return tags


def decode_tile(raw, dtype, side, predictor):
    """Undo deflate and the TIFF predictor (1 none, 2 differences, 3 floating point)."""
    flat = np.frombuffer(zlib.decompress(raw), np.uint8)
    width = np.dtype(dtype).itemsize
    if predictor == 3:
        planes = np.cumsum(flat.reshape(side, side * width), axis=1, dtype=np.uint8).reshape(side, width, side)
        return np.ascontiguousarray(planes[:, ::-1].transpose(0, 2, 1)).view(dtype).reshape(side, side)
    a = flat.view(dtype).reshape(side, side)
    return np.cumsum(a, axis=1, dtype=dtype) if predictor == 2 else a


def read_window(url, want, pool):
    """Read part of a tiled GeoTIFF. `want(tags)` returns (row, column, rows, columns). Returns (array, tags, stats)."""
    host = urlsplit(url).hostname or ""
    if not (url.startswith("https://") and host.endswith(HOSTS)):
        raise Problem("The catalogue pointed to an unexpected address.")
    size = HEAD
    while True:
        head, r, wait, ms = fetch("GET", url, headers={"Range": f"bytes=0-{size - 1}"})
        if r.status_code != 206:
            raise Problem("The image store did not allow a partial read.")
        try:
            tags = tiff_tags(head)
            break
        except struct.error:                    # the tile list is longer than what was read
            size *= 8
            if size > 5_000_000:
                raise Problem("This image has a header the app cannot read.")
    width, height, side = tags[256][0], tags[257][0], tags[322][0]
    bits, predictor = tags[258][0], tags.get(317, (1,))[0]
    if tags[259][0] not in (8, 32946) or (bits, tags.get(339, (1,))[0]) not in ((8, 1), (32, 3)) or side != tags[323][0]:
        raise Problem("This image uses a compression the app cannot read.")
    dtype = np.uint8 if bits == 8 else np.dtype("<f4")
    r0, c0, rows, cols = want(tags)
    across = math.ceil(width / side)
    out = np.zeros((rows, cols), dtype)
    tiles = [(tr, tc) for tr in range(max(r0, 0) // side, (min(r0 + rows, height) - 1) // side + 1)
             for tc in range(max(c0, 0) // side, (min(c0 + cols, width) - 1) // side + 1)]

    def one(place):
        i = place[0] * across + place[1]
        offset, length = tags[324][i], tags[325][i]
        if not length:                          # a tile with no data is not stored
            return place, None, 0.0, 0.0, 0, 0.0
        raw, _, w, m = fetch("GET", url, headers={"Range": f"bytes={offset}-{offset + length - 1}"})
        t = time.perf_counter()
        return place, decode_tile(raw, dtype, side, predictor), w, m, length, time.perf_counter() - t

    t = time.perf_counter()
    got = list(pool.map(one, tiles))
    tiles_ms = time.perf_counter() - t
    for (tr, tc), a, *_ in got:
        if a is None:
            continue
        top, left = tr * side - r0, tc * side - c0
        ys, xs = slice(max(top, 0), min(top + side, rows)), slice(max(left, 0), min(left + side, cols))
        out[ys, xs] = a[ys.start - top:ys.stop - top, xs.start - left:xs.stop - left]
    ms1 = lambda s: round(1000 * s, 1)
    return out, tags, dict(
        width=width, height=height, megapixels=round(width * height / 1e6, 1), file_mb=round(int(r.headers["content-range"].split("/")[1]) / 1e6, 1),
        bits=bits, tile=side, tiles_total=len(tags[324]), tiles_read=len(tiles), read_kb=round((len(head) + sum(g[4] for g in got)) / 1024, 1),
        header_wait_ms=ms1(wait), header_ms=ms1(ms), tile_wait_ms=ms1(float(np.median([g[2] for g in got])) if got else 0), tiles_ms=ms1(tiles_ms),
        decode_ms=ms1(sum(g[5] for g in got)), rows=rows, cols=cols)


# ---------------------------------------------------------------- finding images
def sas_token():
    """Returns (token, seconds to the first byte, or 0 when a saved token is still good)."""
    wait = 0.0
    with _token_lock:
        if time.time() > _token["until"]:
            body, _, wait, _ = fetch("GET", PC + "/sas/v1/token/sentinel-1-rtc")
            d = json.loads(body)
            _token.update(value=d["token"], until=datetime.fromisoformat(d["msft:expiry"].replace("Z", "+00:00")).timestamp() - 300)
        return _token["value"], wait


def search(box, start, end):
    w, s, e, n = box
    ring = [[w, s], [e, s], [e, n], [w, n], [w, s]]
    keep = ["datetime", "platform", "proj:code", "proj:epsg", "sat:relative_orbit", "sat:orbit_state"]
    body, _, wait, total = fetch("POST", PC + "/stac/v1/search", json={
        "collections": ["sentinel-1-rtc"], "limit": 40, "datetime": f"{start}T00:00:00Z/{end}T23:59:59Z",
        "sortby": [{"field": "datetime", "direction": "desc"}], "filter-lang": "cql2-json",
        "filter": {"op": "s_contains", "args": [{"property": "geometry"}, {"type": "Polygon", "coordinates": [ring]}]},
        "fields": {"include": ["id", "assets.vv.href", "assets.vh.href"] + ["properties." + k for k in keep], "exclude": ["links", "geometry", "bbox"]}})
    found = [dict(id=f["id"], vv=f["assets"]["vv"]["href"], vh=f["assets"]["vh"]["href"], **{k: f["properties"].get(k) for k in keep})
             for f in json.loads(body)["features"] if {"vv", "vh"} <= set(f["assets"])]
    for f in found:                             # older items give the map projection as a number
        f["proj:code"] = f["proj:code"] or f"EPSG:{f['proj:epsg']}"
    return found, wait, total, len(body)


_roads = {}


def find_roads(lat, lon, dlat, dlon):
    """OpenStreetMap roads around the field: (elements, seconds to the first byte, KB). The last 20 places are kept,
    so changing the date or size does not ask the public server again."""
    key = (round(lat, 5), round(lon, 5))
    if key in _roads:
        return _roads[key], 0.0, 0.0
    ask = lambda: fetch("POST", ROADS, data={"data": route.QUERY.format(lat - dlat, lon - dlon, lat + dlat, lon + dlon)}, timeout=12,
                        headers={"User-Agent": "field-route-planner/1.0"})
    try:
        body, _, wait, _ = ask()
    except httpx.HTTPStatusError as e:
        if e.response.status_code not in (429, 504):
            raise
        time.sleep(2)                           # the public server is busy: wait a little and ask once more
        body, _, wait, _ = ask()
    reply = json.loads(body)
    if "remark" in reply:                       # the server ran out of time and sent part of the roads
        raise ValueError("incomplete roads")
    found = reply["elements"]
    if len(_roads) >= 20:
        _roads.pop(next(iter(_roads)), None)
    _roads[key] = found
    return found, wait, len(body) / 1024


def dry_season(day):
    """March and April before the monsoon that `day` belongs to."""
    y = day.year if day >= date(day.year, 5, 1) else day.year - 1
    return date(y, 3, 1), date(y, 4, 30)


# ---------------------------------------------------------------- pictures and figures
def picture(a):
    """Grey pictures as JPEG (speckle does not compress as PNG), see-through ones as PNG."""
    f, kind = io.BytesIO(), "jpeg" if a.ndim == 2 else "png"
    Image.fromarray(a).save(f, kind)
    return f"data:image/{kind};base64," + base64.b64encode(f.getvalue()).decode()


def grey(db):
    """Black is the darkest 2%, white the brightest 2%. Gaps are black."""
    lo, hi = np.nanpercentile(db, [2, 98])
    return (np.clip((np.nan_to_num(db, nan=lo) - lo) / max(hi - lo, 1e-6), 0, 1) * 255).astype(np.uint8)


def quality(power):
    """How usable the read part of a radar image is. `looks` is the usual speckle figure (higher is smoother):
    mean squared over variance in 5 x 5 pixel blocks, taking the middle block."""
    ok = np.isfinite(power)
    if not ok.any():
        return dict(valid=0.0)
    n = power.shape[0] // 5 * 5
    blocks = power[:n, :n].reshape(n // 5, 5, n // 5, 5).swapaxes(1, 2).reshape(-1, 25)
    blocks = blocks[np.isfinite(blocks).all(1)]
    looks = float(np.median(blocks.mean(1) ** 2 / np.maximum(blocks.var(1), 1e-12))) if len(blocks) else None
    db = 10 * np.log10(power[ok])
    lo, mid, hi = np.percentile(db, [5, 50, 95])
    return dict(valid=round(float(ok.mean()), 4), looks=looks and round(looks, 1), db_low=round(float(lo), 1), db_mid=round(float(mid), 1), db_high=round(float(hi), 1))


# ---------------------------------------------------------------- the run
def timed(name, started, ended, wait=0.0, kb=0.0, note=""):
    """A finished step. Times come in as seconds and go out as milliseconds."""
    return dict(type="step", layer=LAYER[name], name=name, at=round(1000 * started, 1), wait=round(1000 * wait, 1), ms=round(1000 * (ended - started), 1), kb=round(kb, 1), note=note)


_ready = {"until": 0.0}


def prepare(begin):
    """Wakes what a run needs before anyone taps: the archive's catalogue and the pass to read images. The open
    connections and the pass are kept, so the next run starts faster. Repeats within 5 minutes cost nothing."""
    now = lambda: time.perf_counter() - begin
    try:
        for name in ("Catalogue", "Access"):
            t, wait, kb = now(), 0.0, 0.0
            yield dict(type="begin", layer=0, name=name, at=round(1000 * t, 1))
            if name == "Access":
                _, wait = sas_token()
            elif time.time() > _ready["until"]:
                body, _, wait, _ = fetch("GET", PC + "/stac/v1/collections/sentinel-1-rtc")
                kb = len(body) / 1024
                _ready["until"] = time.time() + 300
            yield timed(name, t, now(), wait, kb, "" if wait else "already open")
        yield dict(type="layer", n=0, state="done", at=round(1000 * now(), 1))
    except httpx.HTTPError as e:
        yield dict(type="error", message="The satellite archive did not answer. Try again.", detail=type(e).__name__)


def analyse(lat, lon, day, size_m, begin=None):
    """Yields events as they happen. Runs the downloads in threads and hands their events over through a queue."""
    begin = begin or time.perf_counter()
    events = queue.Queue()
    now = lambda: time.perf_counter() - begin

    def step(name, started, wait=0.0, kb=0.0, note=""):
        events.put(timed(name, started, now(), wait, kb, note))

    def work():
        try:
            run(lat, lon, day, size_m, events, step, now)
        except Problem as e:
            events.put(dict(type="error", message=str(e)))
        except httpx.HTTPError as e:
            events.put(dict(type="error", message="The satellite archive did not answer. Try again.", detail=type(e).__name__))
        except Exception:
            events.put(dict(type="error", message="Something went wrong with this field."))
            raise
        finally:
            events.put(None)

    threading.Thread(target=work, daemon=True).start()
    while (event := events.get()) is not None:
        yield event


def run(lat, lon, day, size_m, events, step, now):
    def start(name):
        t = now()
        events.put(dict(type="begin", layer=LAYER[name], name=name, at=round(1000 * t, 1)))
        return t

    def layer(n, state):
        events.put(dict(type="layer", n=n, state=state, at=round(1000 * now(), 1)))

    def look_up_roads():
        t = start("Roads")
        found, wait, kb = find_roads(lat, lon, dlat, dlon)
        step("Roads", t, wait, kb, "OpenStreetMap" if wait else "already read")
        return found

    layer(1, "start")
    half = SIDE * PIXEL / 2 + 100
    dlat, dlon = half / 110_570, half / (111_320 * math.cos(math.radians(lat)))
    box = (lon - dlon, lat - dlat, lon + dlon, lat + dlat)
    # the roads are for layer 4. They are read ahead, in their own thread, so the answer never waits for them
    ahead = ThreadPoolExecutor(1)
    road_job = ahead.submit(look_up_roads)
    ahead.shutdown(wait=False)
    # one pool for the images and another for their tiles, so an image never waits for itself
    with ThreadPoolExecutor(8) as pool, ThreadPoolExecutor(24) as tile_pool:
        def look(name, since, until):
            t = start(name)
            found, wait, _, size = search(box, since, until)
            step(name, t, wait, size / 1024, f"{len(found)} images")
            return found

        def sign():
            t = start("Access")
            token, wait = sas_token()
            step("Access", t, wait, note="" if wait else "already open")
            layer(0, "done")
            return token

        first, last = dry_season(day)
        later = pool.submit(look, "Find latest", day - timedelta(days=60), day)
        dry = pool.submit(look, "Find dry season", first, last)
        token = pool.submit(sign)
        lon0, lat0 = math.floor(lon / 3) * 3, math.floor(lat / 3) * 3
        tile = f"{'N' if lat0 >= 0 else 'S'}{abs(lat0):02d}{'E' if lon0 >= 0 else 'W'}{abs(lon0):03d}"

        after, before = None, None
        for scene in later.result():
            same = [d for d in dry.result() if d["sat:relative_orbit"] == scene["sat:relative_orbit"] and d["proj:code"] == scene["proj:code"]]
            if same:
                after, before = scene, same[0]
                break
        if not after:
            raise Problem("No radar image pair covers this field for that date. Try another date.")

        code = after["proj:code"]
        x, y = Transformer.from_crs(4326, code, always_xy=True).transform(lon, lat)
        west, north = round(x / PIXEL) * PIXEL - SIDE * PIXEL / 2, round(y / PIXEL) * PIXEL + SIDE * PIXEL / 2
        # where each output pixel of the overlay falls in the window (the map is Web Mercator, the images are UTM)
        t = start("Line up")
        to_map = Transformer.from_crs(4326, 3857, always_xy=True)
        inner = 0.96 * SIDE * PIXEL / 2
        (mx0, my0), (mx1, my1) = to_map.transform(lon - inner / (111_320 * math.cos(math.radians(lat))), lat - inner / 110_570), \
            to_map.transform(lon + inner / (111_320 * math.cos(math.radians(lat))), lat + inner / 110_570)
        gx, gy = np.meshgrid(np.linspace(mx0, mx1, SIDE), np.linspace(my1, my0, SIDE))
        ux, uy = Transformer.from_crs(3857, code, always_xy=True).transform(gx, gy)
        pick = (np.clip((north - uy) / PIXEL, 0, SIDE - 1).astype(int), np.clip((ux - west) / PIXEL, 0, SIDE - 1).astype(int))
        sw, ne = Transformer.from_crs(3857, 4326, always_xy=True).transform([mx0, mx1], [my0, my1])
        bounds = [[ne[0], sw[0]], [ne[1], sw[1]]]
        step("Line up", t, note=f"{SIDE} x {SIDE}")

        def radar(scene, when, band):
            t = start(f"{when} {band.upper()}")

            def want(tags):
                sx, ox, oy = tags[33550][0], tags[33922][3], tags[33922][4]
                if sx != PIXEL:
                    raise Problem("This image has an unexpected pixel size.")
                return round((oy - north) / PIXEL), round((west - ox) / PIXEL), SIDE, SIDE

            a, _, s = read_window(f"{scene[band]}?{token.result()}", want, tile_pool)
            step(f"{when} {band.upper()}", t, s["header_wait_ms"] / 1000, s["read_kb"], f"{s['tiles_read']} of {s['tiles_total']} tiles")
            t = time.perf_counter()
            power = np.where(a > 0, a, np.nan)
            q = quality(power)
            if q["valid"] < 0.5:
                raise Problem("The radar image has a gap over this field. Try another date.")
            shown = picture(grey(10 * np.log10(power))[pick])
            events.put(dict(type="image", name=f"{when} {band.upper()}", id=scene["id"], taken=scene["datetime"], platform=scene["platform"],
                            orbit=f"{scene['sat:orbit_state']} {scene['sat:relative_orbit']}", crs=code, pixel_m=PIXEL, **s, **q,
                            process_ms=round(1000 * (time.perf_counter() - t), 1), picture=shown, bounds=bounds))
            return power

        def land():
            t = start("Cropland")
            gx, gy = np.meshgrid(west + 20 * (np.arange(SIDE // 2) + 0.5), north - 20 * (np.arange(SIDE // 2) + 0.5))
            lo, la = Transformer.from_crs(code, 4326, always_xy=True).transform(gx, gy)
            place = {}

            def want(tags):
                d, ox, oy = tags[33550][0], tags[33922][3], tags[33922][4]
                r, c = np.floor((oy - la) / d).astype(int), np.floor((lo - ox) / d).astype(int)
                place.update(r=r - r.min(), c=c - c.min())
                return int(r.min()), int(c.min()), int(np.ptp(r)) + 1, int(np.ptp(c)) + 1

            a, _, s = read_window(WORLDCOVER.format(tile), want, tile_pool)
            step("Cropland", t, s["header_wait_ms"] / 1000, s["read_kb"], f"{s['tiles_read']} of {s['tiles_total']} tiles")
            crop = a[place["r"], place["c"]]
            green = np.zeros((*crop.shape, 4), np.uint8)
            green[crop == 40] = (150, 190, 40, 150)
            events.put(dict(type="image", name="Cropland", id=f"ESA WorldCover 2021 {tile}", taken="2021-01-01T00:00:00Z", platform="Sentinel-1 and 2",
                            crs="EPSG:4326", pixel_m=10, **s, valid=round(float((a > 0).mean()), 4), cropland=round(float((crop == 40).mean()), 4),
                            picture=picture(green[pick[0] // 2, pick[1] // 2]), bounds=bounds))
            return crop

        jobs = {(when, band): pool.submit(radar, scene, when, band) for when, scene in (("After", after), ("Before", before)) for band in ("vv", "vh")}
        crop = pool.submit(land)
        power = {k: j.result() for k, j in jobs.items()}
        try:
            crop = crop.result()
        except (httpx.HTTPError, Problem):          # outside the land cover map: use every pixel and say so
            crop = None

    # layer 2 works on 20 m pixels in decibels: average 2 x 2 in power, then convert
    t = start("Decibels")
    half_size = lambda p: 10 * np.log10(np.nanmean(p.reshape(SIDE // 2, 2, SIDE // 2, 2), axis=(1, 3)))
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        c = dict(s1_vv=half_size(power["After", "vv"]), s1_vh=half_size(power["After", "vh"]), s1_pre_vv=half_size(power["Before", "vv"]),
                 s1_pre_vh=half_size(power["Before", "vh"]), label=np.zeros((SIDE // 2, SIDE // 2), np.int8))
    step("Decibels", t, note=f"{SIDE // 2} x {SIDE // 2}")
    layer(1, "done")

    layer(2, "start")
    t = start("Find water")
    result = water.predictor1(c)
    flood, fit = result["p1"], result["fit_vv"]
    step("Find water", t, note=f"{fit['threshold_db']:.1f} dB, {fit['source']}")

    t = start("Draw")
    seen_db = c["s1_vv"][np.isfinite(c["s1_vv"])]
    counts, edges = np.histogram(seen_db, bins=48, range=np.percentile(seen_db, [0.5, 99.5]))
    rgba = np.zeros((*flood.shape, 4), np.uint8)
    rgba[..., :3], rgba[..., 3] = (0, 90, 255), np.where(flood > 0.5, flood * 235, 0).astype(np.uint8)      # likely water only
    events.put(dict(type="image", name="Flood", id="Paddybird", taken=after["datetime"], platform="layer 2 rule", crs=code, pixel_m=20,
                    rows=SIDE // 2, cols=SIDE // 2, valid=round(float(np.isfinite(c["s1_vv"]).mean()), 4),
                    picture=picture(rgba[pick[0] // 2, pick[1] // 2]), bounds=bounds,
                    histogram=dict(low=round(float(edges[0]), 2), high=round(float(edges[-1]), 2), counts=counts.tolist(),
                                   line=round(fit["threshold_db"], 2), source=fit["source"])))
    step("Draw", t)
    layer(2, "done")

    layer(3, "start")
    t = start("Answer")
    n = max(round(size_m / 20), 1)
    a = (SIDE // 2 - n) // 2
    field = (slice(a, a + n), slice(a, a + n))
    seen = np.isfinite(c["s1_vv"]) & np.isfinite(c["s1_pre_vv"])
    use = seen & (crop == 40) if crop is not None else seen
    masked = bool(use[field].sum() >= 25)          # under 1 ha of cropland: answer for the whole square and say so
    use = use if masked else seen
    if not use[field].any():
        raise Problem("The radar image has a gap over this field. Try another date.")
    sd = share_sd(size_m)
    share = float(flood[field][use[field]].mean())
    p_above = 0.5 * (1 + math.erf((share - TAU) / (sd * math.sqrt(2))))
    above = share > TAU
    step("Answer", t)
    layer(3, "done")
    inputs = dict(lat=lat, lon=lon, size_m=size_m, after=after["id"], before=before["id"], land_cover=crop is not None, vv_db=fit["threshold_db"], vh_db=result["fit_vh"]["threshold_db"], tau=TAU, sd=sd)
    output = dict(call="above" if above else "below", share=round(share, 4), p_right=round(p_above if above else 1 - p_above, 4),
                  low=round(max(0.0, share - 1.96 * sd), 4), high=round(min(1.0, share + 1.96 * sd), 4))
    events.put(dict(type="answer", **output, inputs=inputs, receipt=tool._receipt(inputs, output), sd=sd, tau=TAU, cropland_only=masked,
                    pixels=int(use[field].sum()), hectares=round(int(use[field].sum()) * 0.04, 1), before=before["datetime"], after=after["datetime"],
                    age_days=(datetime.now(timezone.utc) - datetime.fromisoformat(after["datetime"].replace("Z", "+00:00"))).days, ms=round(1000 * now(), 1)))

    layer(4, "start")
    try:
        found = road_job.result()
        t = start("Plan")
        day_plan = route.plan(flood, use, west, north, code, lat, lon, found, share_sd(1000))
        step("Plan", t)
    except Exception:                           # the answer stands on its own, so a missing route never spoils it
        logging.getLogger(__name__).exception("no route")
        day_plan = dict(type="route", problem="The road map did not answer. Tap again for a route.")
    layer(4, "failed" if "problem" in day_plan else "done")
    events.put(day_plan)
