"""Layer 4 on a live field: which 1 km squares to visit first, and a day's drive that keeps off flooded roads.

The planner is the paper's own (layers/, copies of notebooks/paddybird): Algorithm 2 scores a visit by the expected drop
in wrong calls, Algorithm 3 adds the visit with the most gain per extra minute that still fits the day. The roads are
OpenStreetMap's and their flooding is read off the live flood map. There is no real officer: the day starts on the
nearest open road to the tap.
"""
import base64
import zlib

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

import tool
from layers import allocation, roads, routing

UNIT_PX, ACROSS = 50, 5                         # 5 x 5 squares of 1 km, in 20 m pixels
CHECKS, CHECK_MIN, DAY_MIN = 12, 1.5, 240       # notebook 04's day
CLOSE, SLOW = 0.7, 4.0                          # notebook 04's tuned planner (layer4/tuning.json)
DOUBT = 0.10                                    # a square is worth a visit when its call is under 90% sure. The app's own rule
WORST_PX = 5                                    # a road is as wet as its wettest 100 m
QUERY = '[out:json][timeout:10];way["highway"~"^(%s)$"]({},{},{},{});(._;>;);out body;' % "|".join(roads.DRIVABLE)


SIDE = 256                                      # the flood map is 256 x 256 pixels of 20 m


def pack(flood, use, west, north, code):
    """The flood map as one line of text, to go to the browser and back with the roads."""
    planes = np.stack([np.round(np.nan_to_num(flood) * 250), use]).astype(np.uint8)
    return dict(west=float(west), north=float(north), code=code, pixels=base64.b64encode(zlib.compress(planes.tobytes(), 6)).decode())


def unpack(grid):
    size = 2 * SIDE * SIDE
    raw = zlib.decompressobj().decompress(base64.b64decode(grid["pixels"]), size + 1)       # never more than a map's worth
    if len(raw) != size:
        raise ValueError("not a flood map")
    flood, use = np.frombuffer(raw, np.uint8).reshape(2, SIDE, SIDE)
    return np.minimum(flood / 250, 1), use > 0, grid["west"], grid["north"], grid["code"]


def road_shapes(kept, elements):
    """{(u, v): [[lat, lon], ...]} for each graph edge. The graph keeps only junctions (`kept`, OpenStreetMap id to
    graph id); this walks the OpenStreetMap ways between them to get the bends back."""
    pos = {x["id"]: [round(x["lat"], 5), round(x["lon"], 5)] for x in elements if x["type"] == "node"}
    near = {}
    for way in elements:
        for a, b in zip(way.get("nodes", []), way.get("nodes", [])[1:]):
            near.setdefault(a, set()).add(b)
            near.setdefault(b, set()).add(a)
    length = lambda line: sum(np.hypot(a[0] - b[0], a[1] - b[1]) for a, b in zip(line, line[1:]))
    shapes = {}
    for start in kept:
        for first in near.get(start, ()):
            path = [start, first]
            while path[-1] not in kept:
                onward = near[path[-1]] - {path[-2]}
                if len(onward) != 1:
                    break
                path.append(onward.pop())
            if path[-1] in kept:
                key, line = (kept[start], kept[path[-1]]), [pos[p] for p in path]
                if key not in shapes or length(line) < length(shapes[key]):
                    shapes[key] = line
    return shapes


def inside(elements, seen):
    """Cuts each road to the parts whose points are on the flood map."""
    out = [x for x in elements if x["type"] == "node"]
    for way in (x for x in elements if x["type"] == "way"):
        part = []
        for node in way["nodes"] + [None]:
            if node in seen:
                part.append(node)
            else:
                if len(part) > 1:
                    out.append({**way, "nodes": part})
                part = []
    return out


def wettest(line, flood):
    """Highest mean flood score over any 100 m of a road given in pixel (column, row) points."""
    step = [np.linspace(a, b, max(int(np.hypot(*(b - a))), 1), endpoint=False) for a, b in zip(line, line[1:])]
    at = np.concatenate(step + [line[-1:]]).astype(int)
    p = flood[at[:, 1], at[:, 0]]
    return float(p.mean() if len(p) <= WORST_PX else np.convolve(p, np.ones(WORST_PX) / WORST_PX, "valid").max())


def plan(flood, use, west, north, code, lat, lon, elements, sd):
    """The day as a plain dict, or a `note` saying why there is nothing to drive to. `flood` is the score per 20 m pixel, `use` the
    pixels to count. Without `elements` (the roads) it returns only such a note, or None when roads are needed."""
    from pyproj import Transformer              # here, because build_data.py uses this file without it
    n = flood.shape[0]
    to_grid = Transformer.from_crs(4326, code, always_xy=True)
    to_earth = Transformer.from_crs(code, 4326, always_xy=True)
    pixel = lambda lo, la: (lambda x, y: np.stack([(np.asarray(x) - west) / 20, (north - np.asarray(y)) / 20], -1))(*to_grid.transform(lo, la))
    earth = lambda c, r: [[round(float(b), 5), round(float(a), 5)] for a, b in zip(*to_earth.transform(west + 20 * np.asarray(c, float), north - 20 * np.asarray(r, float)))]

    # the squares, their share and call as in layer 3, and what a visit is worth
    a = (n - UNIT_PX * ACROSS) // 2
    units = []
    for i in range(ACROSS * ACROSS):
        r, c = a + UNIT_PX * (i // ACROSS), a + UNIT_PX * (i % ACROSS)
        box = (slice(r, r + UNIT_PX), slice(c, c + UNIT_PX))
        p = flood[box][use[box]]
        if len(p) >= 25:                        # under 1 ha of cropland there is nothing to check
            units.append(dict(p=p, mid=(c + UNIT_PX / 2, r + UNIT_PX / 2), ring=earth([c, c + UNIT_PX, c + UNIT_PX, c], [r, r, r + UNIT_PX, r + UNIT_PX])))
    if not units:
        return dict(type="route", units=[], note="No cropland to check here.")
    P = [u["p"] for u in units]
    survey = allocation.StratSurvey(P, [p > 0.5 for p in P], (0, 0), tool.M, tool.TAU, np.random.default_rng(0))
    survey.pi = np.array([[p[p <= 0.5].mean() if (p <= 0.5).any() else 0, p[p > 0.5].mean() if (p > 0.5).any() else 0] for p in P])
    share = np.array([p.mean() for p in P])
    visit = np.array([allocation.visit_plan(survey, u, CHECKS) for u in range(len(P))])
    after = survey.var_h(visit, survey.p()).sum(1)
    gain = allocation.lookahead_gain(share - tool.TAU, np.full(len(P), sd ** 2), np.minimum(after, sd ** 2))
    wrong = allocation.p_wrong(share - tool.TAU, sd)
    calls = [dict(ring=u["ring"], share=round(float(s), 4), call="above" if s > tool.TAU else "below", p_right=round(float(1 - w), 4)) for u, s, w in zip(units, share, wrong)]
    doubt = wrong > DOUBT
    if not doubt.any():
        return dict(type="route", units=calls, note="No visit needed. Every square is a clear call.")
    if elements is None:
        return None

    points = [x for x in elements if x["type"] == "node"]
    if not points:
        return dict(type="route", units=calls, note="No mapped roads here.")
    at = pixel([x["lon"] for x in points], [x["lat"] for x in points])
    ok = ((at >= 0) & (at < n - 1)).all(1)
    grid = {x["id"]: p for x, p, k in zip(points, at, ok) if k}
    elements = inside(elements, grid)
    try:
        nodes, edges = roads.graph_from_overpass({"elements": elements}, (lon, lat, lon, lat))
    except ValueError:
        return dict(type="route", units=calls, note="No mapped roads here.")
    shape = road_shapes({x["osm_id"]: x["node_id"] for x in nodes}, elements)
    ends = np.array([(e["u"], e["v"]) for e in edges])
    spot = np.array([grid[x["osm_id"]] for x in nodes])
    lines = [shape[u, v] for u, v in ends.tolist()]
    cut = np.cumsum([len(x) for x in lines])[:-1]
    flat = np.array([p for x in lines for p in x])
    wet = np.array([wettest(np.clip(x, 0, n - 1), flood) for x in np.split(pixel(flat[:, 1], flat[:, 0]), cut)])

    # start on the largest stretch of open road, as near the tap as it comes
    shut = wet >= CLOSE
    _, part = connected_components(coo_matrix((np.ones((~shut).sum()), ends[~shut].T), shape=(len(nodes),) * 2), directed=False)
    home = np.flatnonzero(part == np.bincount(part).argmax())
    far = lambda ids, p: np.hypot(*(spot[ids] - p).T)
    depot = home[far(home, pixel(lon, lat)).argmin()]
    door = np.array([far(slice(None), u["mid"]).argmin() for u in units])
    near = np.flatnonzero(doubt & [far(d, u["mid"])[0] < 0.71 * UNIT_PX for d, u in zip(door[:, None], units)])      # in doubt, with a road
    region = dict(edges=ends, base_min=np.array([e["base_min"] for e in edges]), p_edge=wet, xy=spot, depot=depot,
                  unit_node=door)
    service = np.full(len(units), CHECKS * CHECK_MIN)
    D, pred, sites = routing.shortest(region, routing.edge_costs(region, "aware", SLOW, CLOSE))
    order = routing.insertion(gain, D, 1, DAY_MIN, service, allowed=near)[0]
    dry, dry_pred, _ = routing.shortest(region, routing.edge_costs(region, "blind"))
    usual = routing.insertion(gain, dry, 1, DAY_MIN, service, allowed=near)[0]

    def legs(pred, order):
        """Pairs of neighbouring junctions along the drive, there and back."""
        stops = [0] + [v + 1 for v in order] + [0]
        paths = [routing.node_path(pred, sites, a, b) for a, b in zip(stops, stops[1:])]
        return [(a, b) for path in paths for a, b in zip(path, path[1:])]

    closed = {tuple(sorted(e)) for e in ends[shut].tolist()}
    crossed = {tuple(sorted(map(int, e))) for e in legs(dry_pred, usual)} & closed
    line = [p for a, b in legs(pred, order) for p in shape[int(a), int(b)]] if order else []
    clock, here, stops = 0.0, 0, []
    for v in order:
        clock += D[here, v + 1]
        node = nodes[region["unit_node"][v]]
        stops.append(dict(lat=node["lat"], lon=node["lon"], unit=int(v), minute=round(float(clock)), dry=int(visit[v][0]), flooded=int(visit[v][1])))
        clock += service[v]
        here = v + 1
    km = np.array([e["length_km"] for e in edges])
    return dict(type="route", start=[nodes[depot]["lat"], nodes[depot]["lon"]], stops=stops, line=line, closed=[lines[i] for i in np.flatnonzero(shut)],
                units=calls, doubt=int(doubt.sum()),
                minutes=round(float(clock + D[here, 0])), drive=round(float(clock + D[here, 0] - service[order].sum())), checks=CHECKS * len(order), day=DAY_MIN, visit=CHECKS * CHECK_MIN,
                road_km=round(float(km.sum()), 1), closed_km=round(float(km[shut].sum()), 1), cut_off=int(doubt.sum() - np.isfinite(D[0, 1 + near]).sum()), usual_blocked=len(crossed),
                wrong_before=round(float(wrong.sum()), 2), wrong_after=round(float(wrong.sum() - gain[order].sum()), 2))
