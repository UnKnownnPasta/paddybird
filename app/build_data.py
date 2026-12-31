"""Build app/data.json (what notebook 05 shows) from the committed artifacts of layers 1 to 4, and copy the rules the
site runs from notebooks/paddybird. Run from anywhere:

    python app/build_data.py

Needs the notebook packages (numpy, pandas, pyarrow, scipy). The app itself does not.
"""
import json
import pathlib
import sys

import numpy as np
import pandas as pd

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

    return dict(tau=hyper["tau"], m=hyper["m"], map_sd=round(hyper["map_rmse"], 6), areas=AREAS, units=units, routes=routes)


if __name__ == "__main__":
    out = pathlib.Path(__file__).parent / "data.json"
    data = build()
    out.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    # the live site is deployed from app/ alone, so it carries copies of layer 2's rule and layer 4's planner
    for copy in ("water.py", "layers/allocation.py", "layers/selection.py", "layers/routing.py", "layers/roads.py"):
        (out.parent / copy).write_bytes((ROOT / "notebooks" / "paddybird" / pathlib.Path(copy).name).read_bytes())
    print(f"wrote {out.name}: {len(data['units'])} units, {len(data['routes'])} routes")
