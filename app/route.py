"""Layer 4 on a live field: which 1 km squares to visit first, and a day's drive that keeps off flooded roads.

The planner is the paper's own (layers/, copies of notebooks/paddybird): Algorithm 2 scores a visit by the expected drop
in wrong calls, Algorithm 3 adds the visit with the most gain per extra minute that still fits the day. The roads are
OpenStreetMap's, read from OpenFreeMap's vector tiles, and their flooding is read off the live flood map. There is no
real officer: the day starts at the junction nearest the tap on the largest connected stretch of open road.
"""
import math

import numpy as np
import shapely
from pyproj import Transformer
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

import tool
from layers import allocation, roads, routing

UNIT_PX, ACROSS = 50, 5                         # 5 x 5 squares of 1 km, in 20 m pixels
CHECKS, CHECK_MIN, DAY_MIN = 12, 1.5, 240       # notebook 04's day
CLOSE, SLOW = 0.7, 4.0                          # notebook 04's tuned planner (layer4/tuning.json)
DOUBT = 0.10                                    # a square is worth a visit when its call is under 90% sure. The app's own rule
WORST_PX = 5                                    # a road is as wet as its wettest 100 m
ZOOM = 14                                       # the most detailed tiles, about 2.4 km across
# the tiles put small roads in one class, which gets the speed of an unnamed road (20 km/h)
CLASSES = {k: k for k in ("motorway", "trunk", "primary", "secondary", "tertiary", "service", "track")} | {"minor": "road"}


# ---------------------------------------------------------------- roads
def tiles_over(w, s, e, n):
    x = lambda lon: int((lon + 180) / 360 * 2 ** ZOOM)
    y = lambda lat: int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * 2 ** ZOOM)
    return [(i, j) for i in range(x(w), x(e) + 1) for j in range(y(n), y(s) + 1)]


def _fields(b):
    """(field number, value) pairs of a protobuf message. Values are numbers or bytes."""
    at = 0

    def number():
        nonlocal at
        value = shift = 0
        while True:
            byte = b[at]
            at += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
            shift += 7

    while at < len(b):
        key = number()
        kind = key & 7
        if kind == 0:
            yield key >> 3, number()
            continue
        size = number() if kind == 2 else {1: 8, 5: 4}[kind]
        yield key >> 3, b[at:at + size]
        at += size


def _numbers(b):
    out, value, shift = [], 0, 0
    for byte in b:
        value |= (byte & 127) << shift
        shift += 7
        if byte < 128:
            out.append(value)
            value = shift = 0
    return out


def read_tile(b, x, y):
    """Roads in one vector tile, cut at its edge: [(class, longitudes, latitudes)]."""
    found = []
    for layer in (v for k, v in _fields(b) if k == 3):
        parts = list(_fields(layer))
        if next(v for k, v in parts if k == 1) != b"transportation":
            continue
        keys = [v.decode() for k, v in parts if k == 3]
        values = [next(((v.decode() if isinstance(v, bytes) else v) for _, v in _fields(m)), None) for k, m in parts if k == 4]
        extent = next((v for k, v in parts if k == 5), 4096)
        for feature in (dict(_fields(v)) for k, v in parts if k == 2):
            tags = _numbers(feature.get(2, b""))
            road = CLASSES.get({keys[a]: values[c] for a, c in zip(tags[::2], tags[1::2])}.get("class"))
            if feature.get(3) != 2 or not road:
                continue
            code, i, px, py, lines = _numbers(feature[4]), 0, 0, 0, []
            while i < len(code):
                move, count = code[i] & 7, code[i] >> 3
                i += 1
                for _ in range(count):
                    px, py = px + (code[i] >> 1 ^ -(code[i] & 1)), py + (code[i + 1] >> 1 ^ -(code[i + 1] & 1))
                    i += 2
                    lines.append([(px, py)]) if move == 1 else lines[-1].append((px, py))
            for line in shapely.get_parts(shapely.clip_by_rect([shapely.LineString(a) for a in lines if len(a) > 1], 0, 0, extent, extent)):
                xy = shapely.get_coordinates(line) / extent + (x, y)
                found.append((road, xy[:, 0] / 2 ** ZOOM * 360 - 180, np.degrees(np.arctan(np.sinh(math.pi * (1 - 2 * xy[:, 1] / 2 ** ZOOM))))))
    return found


def network(lines, n):
    """Junctions and the roads between them, from [(class, (column, row) points)]: (junction points, edges, edge lines).
    Roads that touch or cross are joined, 2 m gaps are closed, and only the largest connected network is kept."""
    kind = [k for k, _ in lines]
    whole = shapely.clip_by_rect([shapely.LineString(p) for _, p in lines], 0, 0, n - 1, n - 1)
    ends = shapely.get_coordinates([shapely.get_point(p, k) for p in shapely.get_parts(whole) for k in (0, -1)])
    if not len(ends):
        return np.empty((0, 2)), [], []
    joined = shapely.union_all(shapely.snap(shapely.union_all(whole), shapely.MultiPoint(np.unique(ends, axis=0)), 0.1))
    parts = [p for p in shapely.get_parts(joined) if p.geom_type == "LineString"]
    middle = shapely.line_interpolate_point(parts, 0.5, normalized=True)
    source = shapely.STRtree(whole).nearest(middle)
    tips = np.array([shapely.get_coordinates(p)[[0, -1]] for p in parts]).reshape(-1, 2).round(2)
    spot, which = np.unique(tips, axis=0, return_inverse=True)
    pairs = np.sort(which.reshape(-1, 2), axis=1)
    _, group = connected_components(coo_matrix((np.ones(len(pairs)), pairs.T), shape=(len(spot),) * 2), directed=False)
    main = group == np.bincount(group).argmax()
    new, best = np.cumsum(main) - 1, {}
    for (u, v), part, s in zip(pairs.tolist(), parts, source):
        if u == v or not main[u]:
            continue
        km = part.length * 0.02
        minutes = 60 * km / roads._speed(kind[s])
        if (u, v) not in best or minutes < best[u, v][0]["base_min"]:         # the graph keeps one road per pair
            best[u, v] = dict(u=int(new[u]), v=int(new[v]), length_km=km, base_min=minutes), shapely.get_coordinates(part), tuple(spot[u]) == tuple(shapely.get_coordinates(part)[0].round(2))
    return spot[main], [e for e, _, _ in best.values()], [p if forward else p[::-1] for _, p, forward in best.values()]


def wettest(line, flood):
    """Highest mean flood score over any 100 m of a road given in pixel (column, row) points."""
    step = [np.linspace(a, b, max(int(np.hypot(*(b - a))), 1), endpoint=False) for a, b in zip(line, line[1:])]
    at = np.concatenate(step + [line[-1:]]).astype(int)
    p = flood[at[:, 1], at[:, 0]]
    return float(p.mean() if len(p) <= WORST_PX else np.convolve(p, np.ones(WORST_PX) / WORST_PX, "valid").max())


# ---------------------------------------------------------------- the day
def plan(flood, use, west, north, code, lat, lon, sd, find_roads):
    """The day as a plain dict, or a `note` saying why there is nothing to drive to. `flood` is the score per 20 m pixel, `use` the
    pixels to count. `find_roads` is called only when some square is in doubt, and returns what read_tile does."""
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
        return dict(type="route", units=calls, note="No visit planned. Every square is at least 90% sure.")

    lines = [(k, pixel(lo, la)) for k, lo, la in find_roads()]
    spot, edges, shapes = network(lines, n) if lines else ([], [], [])
    if not edges:
        return dict(type="route", units=calls, note="No mapped roads here.")
    ends = np.array([(e["u"], e["v"]) for e in edges])
    shape = {(e["u"], e["v"]): earth(*p.T) for e, p in zip(edges, shapes)}
    shape |= {(v, u): line[::-1] for (u, v), line in shape.items()}
    wet = np.array([wettest(p, flood) for p in shapes])

    # start on the largest stretch of open road, as near the tap as it comes
    shut = wet >= CLOSE
    _, part = connected_components(coo_matrix((np.ones((~shut).sum()), ends[~shut].T), shape=(len(spot),) * 2), directed=False)
    home = np.flatnonzero(part == np.bincount(part).argmax())
    far = lambda ids, p: np.hypot(*(spot[ids] - p).T)
    depot = home[far(home, pixel(lon, lat)).argmin()]
    close = lambda d, u: far([d], u["mid"])[0] < 0.71 * UNIT_PX                                    # inside the square, or nearly
    door = np.array([d if close(d := home[far(home, u["mid"]).argmin()], u) else far(slice(None), u["mid"]).argmin() for u in units])
    near = np.flatnonzero(doubt & [close(d, u) for d, u in zip(door, units)])                      # in doubt, with a road
    region = dict(edges=ends, base_min=np.array([e["base_min"] for e in edges]), p_edge=wet, xy=spot, depot=depot,
                  unit_node=door)
    service = np.full(len(units), CHECKS * CHECK_MIN)
    D, pred, sites = routing.shortest(region, routing.edge_costs(region, "aware", SLOW, CLOSE))
    order = routing.insertion(gain, D, 1, DAY_MIN, service, allowed=near)[0]
    if not order:
        return dict(type="route", units=calls, note="No open road to a square in doubt.")
    dry, dry_pred, _ = routing.shortest(region, routing.edge_costs(region, "blind"))
    usual = routing.insertion(gain, dry, 1, DAY_MIN, service, allowed=near)[0]

    def legs(pred, order):
        """Pairs of neighbouring junctions along the drive, there and back."""
        stops = [0] + [v + 1 for v in order] + [0]
        paths = [routing.node_path(pred, sites, a, b) for a, b in zip(stops, stops[1:])]
        return [(a, b) for path in paths for a, b in zip(path, path[1:])]

    closed = {tuple(sorted(e)) for e in ends[shut].tolist()}
    crossed = {tuple(sorted(map(int, e))) for e in legs(dry_pred, usual)} & closed
    line = [p for a, b in legs(pred, order) for p in shape[int(a), int(b)]]
    clock, here, stops = 0.0, 0, []
    for v in order:
        clock += D[here, v + 1]
        stops.append(dict(at=earth(*spot[[door[v]]].T)[0], unit=int(v), minute=round(float(clock)), dry=int(visit[v][0]), flooded=int(visit[v][1]),
                          W=[round(float((P[v] <= 0.5).mean()), 6), round(float((P[v] > 0.5).mean()), 6)], f=survey.pi[v].round(6).tolist()))
        clock += service[v]
        here = v + 1
    km = np.array([e["length_km"] for e in edges])
    return dict(type="route", m=tool.M, enough=tool.ENOUGH, start=earth(*spot[[depot]].T)[0], stops=stops, line=line, closed=[shape[u, v] for u, v in ends[shut].tolist()],
                units=calls, doubt=int(doubt.sum()),
                minutes=round(float(clock + D[here, 0])), drive=round(float(clock + D[here, 0] - service[order].sum())), checks=CHECKS * len(order), day=DAY_MIN, visit=CHECKS * CHECK_MIN,
                road_km=round(float(km.sum()), 1), closed_km=round(float(km[shut].sum()), 1), cut_off=int(doubt.sum() - np.isfinite(D[0, 1 + near]).sum()), usual_blocked=len(crossed),
                wrong_before=round(float(wrong.sum()), 2), wrong_after=round(float(wrong.sum() - gain[order].sum()), 2))
