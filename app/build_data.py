"""Build app/data.json (the numbers) and app/static/map.json plus flood/*.png (what the map draws) from the
committed artifacts of layers 1 to 4. Run from anywhere:

    python app/build_data.py

Needs the notebook packages (numpy, pandas, pyarrow, scipy). The app itself does not.
"""
import json
import pathlib
import sys

import numpy as np
import pandas as pd
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
ART = ROOT / "notebooks" / "artifacts"
sys.path.insert(0, str(ROOT / "notebooks"))
from paddybird import estimator as E, routing as R  # noqa: E402

AREAS = {
    "godavari": "Practice area, Godavari delta. The roads are real. The flood map is simulated.",
    "india": "Real radar flood map, India event of Sen1Floods11. No routes are planned here.",
}


def groups(p, w):
    """Weight and mean map probability of the plots mapped dry (p <= 0.5) and mapped flooded."""
    g = [p <= 0.5, p > 0.5]
    return ([round(float(w[x].sum() / w.sum()), 6) for x in g],
            [round(float(np.average(p[x], weights=w[x])), 6) if x.any() else 0.0 for x in g])


def build():
    hyper = json.loads((ART / "layer3" / "hyper.json").read_text())
    units = []

    reg = R.load_region(ART, seed=4)                       # the region and seed notebook 04 plans on
    grid = pd.read_parquet(ART / "layer1" / "units_grid.parquet").set_index("unit_id")
    for uid, p in zip(reg["unit_id"], reg["P"]):
        W, f = groups(p, np.ones(len(p)))
        units.append(dict(id=uid, area="godavari", lat=round(float(grid.lat[uid]), 5), lon=round(float(grid.lon[uid]), 5),
                          W=W, f=f, evidence="Simulated flood layer, no satellite scene"))

    chips, _ = E.load_layer2_chips(ART)
    te = E.frames_from_chips(chips, E.load_layer1_units(ART))["test"]
    xy = pd.read_parquet(ART / "layer1" / "units_chips.parquet").set_index("unit_id")
    raw = pd.read_csv(ART / "layer3" / "unit_calls.csv").set_index("unit_id").theta_map_raw
    for u, uid in enumerate(map(str, te.unit_ids)):
        i = te.unit == u
        W, f = groups(te.f[i], te.w[i])
        assert abs(W[0] * f[0] + W[1] * f[1] - raw[uid]) < 1e-4, f"{uid}: map share differs from layer 3"
        units.append(dict(id=uid, area="india", lat=round(float(xy.lat[uid]), 5), lon=round(float(xy.lon[uid]), 5),
                          W=W, f=f, evidence=f"Sentinel-1, Sen1Floods11 chip {xy.chip[uid]}"))

    plan = {}
    for c in json.loads((ART / "layer4" / "checks_day1.json").read_text()):
        plan.setdefault(c["unit"], {})[c["stratum"]] = c["planned_checks"]
    routes = [dict(officer=f"Officer {r['officer']}", minutes=round(r["planned_minutes"]),
                   stops=[dict(unit_id=s, dry=plan[s]["mapped_dry"], flooded=plan[s]["mapped_flooded"]) for s in r["units"]])
              for r in json.loads((ART / "layer4" / "routes_day1.json").read_text())["routes"]]

    frame = json.loads((ART / "layer4" / "inclusion_probs.json").read_text())["units"]
    no_road = [u["unit"] for u in frame if not u["in_frame"]]        # flooded roads cut these off for the day

    return dict(tau=hyper["tau"], m=hyper["m"], map_sd=round(hyper["map_rmse"], 6), areas=AREAS, units=units, routes=routes, no_road=no_road)


def road_shapes(nodes):
    """{(u, v): [[lat, lon], ...]} for each graph edge. Layer 1 keeps only junctions; this walks the cached
    OpenStreetMap ways between them to get the bends back."""
    osm = json.loads((ROOT / "notebooks" / "data" / "osm_godavari_block.json").read_text(encoding="utf-8"))["osm"]["elements"]
    pos = {x["id"]: [round(x["lat"], 5), round(x["lon"], 5)] for x in osm if x["type"] == "node"}
    kept = {int(o): int(i) for o, i in zip(nodes.osm_id, nodes.node_id)}
    near = {}
    for way in osm:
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


def build_map():
    """Unit boxes, route lines, flooded roads and flood image boxes, all as [lat, lon]. Returns (map, images)."""
    box = lambda w, s, e, n: [[round(float(s), 5), round(float(w), 5)], [round(float(n), 5), round(float(e), 5)]]
    grid = pd.read_parquet(ART / "layer1" / "units_grid.parquet")
    units = {g.unit_id: box(g.west, g.south, g.east, g.north) for g in grid.itertuples()}

    cu = pd.read_parquet(ART / "layer1" / "units_chips.parquet").set_index("unit_id")
    where = pd.read_parquet(ART / "layer1" / "chips.parquet").set_index("chip")
    maps = {c["chip"]: c for c in E.load_layer2_chips(ART)[0]}
    images, flood = {}, {}
    for uid in map(str, pd.read_csv(ART / "layer3" / "unit_calls.csv").unit_id):
        u, b = cu.loc[uid], where.loc[cu.chip[uid]]
        rows, cols = maps[u.chip]["prob"].shape
        lon, lat = (lambda c: b.west + (b.east - b.west) * c / cols), (lambda r: b.north - (b.north - b.south) * r / rows)
        units[uid] = box(lon(u.c0), lat(u.r1), lon(u.c1), lat(u.r0))
        if u.chip not in images:                           # blue where the map says flooded cropland, clear elsewhere
            shade = np.clip(np.nan_to_num(maps[u.chip]["prob"]), 0, 1) * (maps[u.chip]["paddy"] > 0)
            rgba = np.zeros((rows, cols, 4), np.uint8)
            rgba[..., :3], rgba[..., 3] = (0, 70, 200), (shade * 230).astype(np.uint8)
            images[u.chip], flood[u.chip] = rgba, box(b.west, b.south, b.east, b.north)

    nodes = pd.read_parquet(ART / "layer1" / "roads_nodes.parquet").sort_values("node_id")
    road = road_shapes(nodes)
    reg = R.load_region(ART, seed=4)
    wet = [road[a, b] for (a, b), p in zip(reg["edges"].tolist(), reg["p_edge"]) if p > 0.5]
    lines = [[p for a, b in zip(r["node_path"], r["node_path"][1:]) if a != b for p in road[a, b]] for r in json.loads((ART / "layer4" / "routes_day1.json").read_text())["routes"]]
    return dict(units=units, routes=lines, wet_roads=wet, flood=flood), images


if __name__ == "__main__":
    out = pathlib.Path(__file__).parent / "data.json"
    data = build()
    out.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    geometry, images = build_map()
    static = out.parent / "static"
    # the live site is deployed from app/ alone, so it carries copies of layer 2's rule and layer 4's planner
    for copy in ("water.py", "layers/allocation.py", "layers/selection.py", "layers/routing.py", "layers/roads.py"):
        (out.parent / copy).write_bytes((ROOT / "notebooks" / "paddybird" / pathlib.Path(copy).name).read_bytes())
    (static / "map.json").write_text(json.dumps(geometry, separators=(",", ":")), encoding="utf-8", newline="\n")
    (static / "flood").mkdir(exist_ok=True)
    for chip, rgba in images.items():
        Image.fromarray(rgba).save(static / "flood" / f"{chip}.png", optimize=True)
    print(f"wrote {out.name}: {len(data['units'])} units, {len(data['routes'])} routes")
