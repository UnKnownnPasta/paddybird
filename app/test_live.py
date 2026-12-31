"""Live analysis with no network: small GeoTIFFs are made here and served by a stand-in for live.fetch."""
import json
import pathlib
import struct
import zlib
from datetime import date

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pyproj import Transformer

import live
import server

LAT, LON, CODE = 26.38, 91.05, "EPSG:32646"
X, Y = Transformer.from_crs(4326, CODE, always_xy=True).transform(LON, LAT)
WEST, NORTH = round(X / 10) * 10 - 8000, round(Y / 10) * 10 + 8000        # a 16 km image around the field


def tiff(a, pixel, west, north, predictor=1, side=512):
    """A tiled, deflated, little-endian TIFF like the real ones."""
    h, w = a.shape
    blobs = []
    for r in range(0, h, side):
        for c in range(0, w, side):
            t = np.zeros((side, side), a.dtype)
            part = a[r:r + side, c:c + side]
            t[:part.shape[0], :part.shape[1]] = part
            raw = t.astype(a.dtype).view(np.uint8).reshape(side, side, a.dtype.itemsize)
            if predictor == 3:
                raw = np.diff(raw[:, :, ::-1].transpose(0, 2, 1).reshape(side, -1), axis=1, prepend=np.uint8(0)).astype(np.uint8)
            blobs.append(zlib.compress(raw.tobytes()))
    n, flt = len(blobs), a.dtype.kind == "f"
    extra, at = b"", 8 + 2 + 12 * 12 + 4
    entries = []

    def tag(number, kind, values):
        nonlocal extra
        data = struct.pack(f"<{len(values)}{live._CODE[kind]}", *values)
        if len(data) > 4:
            entries.append(struct.pack("<HHII", number, kind, len(values), at + len(extra)))
            extra += data
        else:
            entries.append(struct.pack("<HHI", number, kind, len(values)) + data.ljust(4, b"\0"))

    first = at + 2 * 4 * n + 24 + 48
    offsets = np.cumsum([first] + [len(b) for b in blobs[:-1]]).tolist()
    for number, kind, values in ((256, 3, [w]), (257, 3, [h]), (258, 3, [8 * a.dtype.itemsize]), (259, 3, [8]), (317, 3, [predictor]), (322, 3, [side]), (323, 3, [side]),
                                 (324, 4, offsets), (325, 4, [len(b) for b in blobs]), (339, 3, [3 if flt else 1]), (33550, 12, [pixel, pixel, 0.0]),
                                 (33922, 12, [0.0, 0.0, 0.0, west, north, 0.0])):
        tag(number, kind, values)
    return struct.pack("<2sHIH", b"II", 42, 8, 12) + b"".join(entries) + struct.pack("<I", 0) + extra + b"".join(blobs)


def scene(name, when, orbit=150):
    href = "https://x.blob.core.windows.net/{}-{}.tif"
    return {"id": name, "assets": {b: {"href": href.format(name, b)} for b in ("vv", "vh")},
            "properties": {"datetime": when, "platform": "sentinel-1a", "proj:code": CODE, "sat:relative_orbit": orbit, "sat:orbit_state": "descending"}}


def town(x, y):
    """One vector tile of a 9 x 9 grid of minor roads, 500 m apart, around the field."""
    def number(v):
        out = bytearray()
        while v > 127:
            out.append(v & 127 | 128)
            v >>= 7
        return bytes(out + bytes([v]))

    text = lambda field, b: number(field << 3 | 2) + number(len(b)) + b
    back = Transformer.from_crs(CODE, 4326, always_xy=True)
    side = 2 ** live.route.ZOOM

    def place(east, south):                     # to whole tile units, as the real tiles store it
        lon, lat = back.transform(X + east, Y - south)
        return [round(4096 * ((lon + 180) / 360 * side - x)), round(4096 * ((1 - np.arcsinh(np.tan(np.radians(lat))) / np.pi) / 2 * side - y))]

    features = b""
    for k in range(9):
        for ends in ([(-2000, 500 * k - 2000), (2000, 500 * k - 2000)], [(500 * k - 2000, -2000), (500 * k - 2000, 2000)]):
            p, q = (place(*e) for e in ends)
            zigzag = lambda v: v << 1 if v >= 0 else -v << 1 | 1
            path = [1 << 3 | 1, *map(zigzag, p), 1 << 3 | 2, *(zigzag(j - i) for i, j in zip(p, q))]
            features += text(2, text(2, bytes([0, 0])) + number(3 << 3) + number(2) + text(4, b"".join(map(number, path))))
    return text(3, text(1, b"transportation") + features + text(3, b"class") + text(4, text(1, b"minor")) + number(5 << 3) + number(4096))


@pytest.fixture
def archive(monkeypatch):
    rng = np.random.default_rng(0)
    land = lambda db: (10 ** (db / 10) * rng.gamma(4, 1 / 4, (1600, 1600))).astype("<f4")
    files = {f"{when}-{band}": land(db) for when in ("dry", "wet") for band, db in (("vv", -8), ("vh", -14))}
    for band in ("vv", "vh"):
        files["wet-" + band][:, 740:860] *= 0.03                           # a 1.2 km flooded strip through the field
    cover = np.full((1200, 1200), 40, np.uint8)
    blobs = {k: tiff(v, 10.0, WEST, NORTH, predictor=3) for k, v in files.items()}
    blobs["cover"] = tiff(cover, 1 / 12000, LON - 0.05, LAT + 0.05)
    blobs["bare"] = tiff(cover + 20, 1 / 12000, LON - 0.05, LAT + 0.05)
    state = {"scenes": [scene("wet", "2026-07-15T00:00:00Z")]}

    class Reply:
        status_code = 206
        headers = {}

    def fetch(method, url, headers=None, json=None, **kw):
        r = Reply()
        if "/search" in url:
            found = state["scenes"] if json["datetime"].startswith("2026-05") or "2026-07" in json["datetime"] else [scene("dry", "2026-04-20T00:00:00Z")]
            return __import__("json").dumps({"features": found}).encode(), r, 0.01, 0.02
        if url.startswith("https://tiles.openfreemap.org/"):
            if state.get("no roads"):
                raise live.httpx.ReadTimeout("slow")
            z = url.split("/")
            body = town(int(z[-2]), int(z[-1])) if len(z) > 4 else b'{"tiles": ["https://tiles.openfreemap.org/{z}/{x}/{y}"]}'
            return body, r, 0.01, 0.02
        if "/token/" in url:
            return b'{"token": "t=1", "msft:expiry": "2099-01-01T00:00:00Z"}', r, 0.01, 0.02
        blob = blobs[state.get("cover", "cover") if "worldcover" in url else url.split("/")[-1].split(".tif")[0]]
        a, b = map(int, headers["Range"][6:].split("-"))
        r.headers = {"content-range": f"bytes {a}-{b}/{len(blob)}"}
        return blob[a:b + 1], r, 0.01, 0.02

    monkeypatch.setattr(live, "fetch", fetch)
    return state


def test_reads_the_right_pixels(archive):
    want = np.arange(1100 * 1300, dtype="<f4").reshape(1100, 1300)
    live_fetch = live.fetch
    blob = tiff(want, 10.0, 0.0, 0.0, predictor=3)
    live.fetch = lambda m, u, headers: (blob[int(headers["Range"][6:].split("-")[0]):int(headers["Range"].split("-")[1]) + 1],
                                        type("R", (), {"status_code": 206, "headers": {"content-range": f"bytes 0-1/{len(blob)}"}}), 0, 0)
    try:
        with live.ThreadPoolExecutor(4) as pool:
            got, _, s = live.read_window("https://x.blob.core.windows.net/a.tif", lambda t: (400, 500, 300, 200), pool)
            edge, *_ = live.read_window("https://x.blob.core.windows.net/a.tif", lambda t: (-10, 1290, 20, 20), pool)
    finally:
        live.fetch = live_fetch
    assert np.array_equal(got, want[400:700, 500:700]) and s["tiles_read"] == 4
    assert np.array_equal(edge[10:, :10], want[:10, 1290:]) and not edge[:10].any() and not edge[:, 10:].any()


@pytest.mark.parametrize("url", ["http://x.blob.core.windows.net/a", "https://evil.example/a", "https://blob.core.windows.net.evil.example/a"])
def test_reads_only_from_the_known_archives(url):
    with pytest.raises(live.Problem):
        live.read_window(url, None, None)


def test_a_flooded_field_is_above_and_every_step_is_timed(archive):
    events = list(live.analyse(LAT, LON, date(2026, 7, 16), 1000))
    kinds = {k: [e for e in events if e["type"] == k] for k in ("step", "image", "answer", "error")}
    assert not kinds["error"]
    answer = kinds["answer"][0]
    assert answer["call"] == "above" and answer["share"] > 0.8 and answer["cropland_only"] and 0.5 <= answer["p_right"] <= 1
    assert {e["name"] for e in kinds["image"]} == {"Before VV", "Before VH", "After VV", "After VH", "Cropland", "Flood"}
    assert all(e["ms"] >= 0 and e["at"] >= 0 for e in kinds["step"]) and len(kinds["step"]) == 15
    order = [(e["n"], e["state"]) for e in events if e["type"] == "layer" and e["n"]]
    assert order == [(n, state) for n in (1, 2, 3, 4) for state in ("start", "done")] and events[-1]["type"] == "route"
    assert sorted(e["name"] for e in events if e["type"] == "begin") == sorted(e["name"] for e in kinds["step"])
    drawn = next(e for e in kinds["image"] if e["name"] == "Flood")["histogram"]
    assert sum(drawn["counts"]) > 60000 and drawn["low"] < drawn["line"] < drawn["high"]
    assert answer["receipt"] == live.tool._receipt(answer["inputs"], {k: answer[k] for k in ("call", "share", "p_right", "low", "high")})
    json.dumps(events)                                   # nothing that cannot be sent, such as NaN from numpy types


def test_the_same_field_when_dry_is_below(archive):
    archive["scenes"] = [scene("dry", "2026-07-15T00:00:00Z")]
    answer = [e for e in live.analyse(LAT, LON, date(2026, 7, 16), 1000) if e["type"] == "answer"][0]
    assert answer["call"] == "below" and answer["share"] < 0.1


def test_nobody_is_sent_where_there_is_nothing_to_check(archive):
    archive["scenes"] = [scene("dry", "2026-07-15T00:00:00Z")]
    events = list(live.analyse(LAT, LON, date(2026, 7, 16), 1000))
    assert "No visit planned" in events[-1]["note"] and len(events[-1]["units"]) == 25 and events[-2]["state"] == "done"
    none = np.zeros((256, 256), bool)
    assert "No cropland" in live.route.plan(none * 1.0, none, WEST, NORTH, CODE, LAT, LON, 0.133, None)["note"]


def test_no_drive_is_planned_where_nothing_grows(archive):
    archive["cover"] = "bare"
    events = list(live.analyse(LAT, LON, date(2026, 7, 16), 1000))
    assert not next(e for e in events if e["type"] == "answer")["cropland_only"]
    assert events[-1]["note"] == "No cropland to check here."


def test_an_image_is_never_compared_with_itself(archive):
    archive["scenes"] = [scene("dry", "2026-04-20T00:00:00Z")]
    events = list(live.analyse(LAT, LON, date(2026, 5, 2), 1000))
    assert events[-1]["type"] == "error" and "pair" in events[-1]["message"]


def test_no_image_is_said_plainly(archive):
    archive["scenes"] = [scene("wet", "2026-07-15T00:00:00Z", orbit=7)]
    events = list(live.analyse(LAT, LON, date(2026, 7, 16), 1000))
    assert events[-1]["type"] == "error" and "date" in events[-1]["message"]


def test_endpoint_streams_and_limits(archive):
    server._recent.clear()
    client = TestClient(server.app)
    body = {"lat": LAT, "lon": LON, "day": "2026-07-16", "size_m": 1000}
    for bad in ({"lat": 51.0}, {"size_m": 9999}, {"day": "2016-01-01"}, {"day": "2099-01-01"}):
        assert client.post("/api/live", json={**body, **bad}).status_code == 422
    r = client.post("/api/live", json=body)
    lines = [json.loads(x) for x in r.text.splitlines()]
    assert r.status_code == 200 and lines[0]["type"] == "server" and lines[-1]["type"] == "route"
    server._recent["testclient"].extend([server.time.monotonic()] * server.PER_MINUTE)
    assert client.post("/api/live", json=body).status_code == 429
    server._recent.clear()
    assert server._running.acquire(blocking=False) and not server._running.release()


def test_getting_ready_opens_the_archive_once(archive, monkeypatch):
    asked, answer = [], live.fetch
    monkeypatch.setattr(live, "fetch", lambda m, url, **kw: asked.append(url) or (b"{}", None, 0.01, 0.02) if "/collections/" in url else answer(m, url, **kw))
    monkeypatch.setattr(live, "_ready", {"until": 0.0})
    for _ in range(2):
        lines = [json.loads(x) for x in TestClient(server.app).get("/api/ready").text.splitlines()]
        assert [e["name"] for e in lines if e["type"] == "step"] == ["Engine", "Catalogue", "Access"]
        assert lines[0]["type"] == "server" and lines[-1] == {**lines[-1], "type": "layer", "n": 0, "state": "done"}
    assert len(asked) == 1


def test_the_day_keeps_off_flooded_roads(archive):
    events = list(live.analyse(LAT, LON, date(2026, 7, 16), 1000))
    r = events[-1]
    assert 71 < r["road_km"] < 73                 # 18 roads of 4 km, joined across the tile edges
    assert 0 < len(r["stops"]) <= r["doubt"] < len(r["units"]) == 25 and r["minutes"] <= r["day"] and r["checks"] == 12 * len(r["stops"])
    for s in r["stops"]:                          # what the phone needs to update a call gives back the map share
        assert s["dry"] + s["flooded"] == r["enough"] and abs(np.dot(s["W"], s["f"]) - r["units"][s["unit"]]["share"]) < 1e-3
    # the flooded strip covers x -600 to +600 m and cuts the grid in two, so the drive stays on one side of it
    x = lambda points: np.array([Transformer.from_crs(4326, CODE, always_xy=True).transform(lo, la)[0] - X for la, lo in points])
    side = x(r["line"])
    assert (side < -600).all() or (side > 600).all()
    assert r["closed_km"] > 5 and r["cut_off"] > 0 and r["usual_blocked"] > 0 and r["wrong_after"] < r["wrong_before"]
    calls = {round(x([u["ring"][0]])[0] / 1000): u["call"] for u in r["units"]}
    assert calls[0] == "above" and calls[-2] == calls[2] == "below"


def test_the_answer_stands_when_the_road_map_is_down(archive):
    archive["no roads"] = True
    events = list(live.analyse(LAT, LON, date(2026, 7, 16), 1000))
    assert [e["type"] for e in events if e["type"] in ("answer", "error", "route")] == ["answer", "route"]
    assert "road map" in events[-1]["problem"]
    assert [e["state"] for e in events if e["type"] == "layer" and e["n"] == 4] == ["start", "failed"]


def test_older_images_that_give_their_projection_as_a_number(archive):
    old = scene("wet", "2026-07-15T00:00:00Z")
    old["properties"].update({"proj:code": None, "proj:epsg": 32646})
    archive["scenes"] = [old]
    assert [e for e in live.analyse(LAT, LON, date(2026, 7, 16), 1000) if e["type"] == "answer"][0]["call"] == "above"


def test_the_layers_are_the_notebooks_own():
    ours = pathlib.Path(live.__file__).parent
    theirs = ours.parent / "notebooks" / "paddybird"
    for f in [ours / "water.py", *(p for p in (ours / "layers").glob("*.py") if p.name != "__init__.py")]:
        assert f.read_text(encoding="utf-8") == (theirs / f.name).read_text(encoding="utf-8"), f.name
    tuned = json.loads((ours.parent / "notebooks/artifacts/layer4/tuning.json").read_text())
    assert (live.route.CLOSE, live.route.SLOW) == (tuned["chosen_p_close"], tuned["chosen_plan_slow"])
