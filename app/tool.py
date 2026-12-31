"""Layer 5, the tool: plain functions over one data file. Standard library only.

    units(checks)               every unit's card, least certain call first
    card(unit_id, checks)       one unit: call, share, chance of being right, evidence, receipt
    routes()                    today's stops for each officer
    claim(unit_id, plot_ha)     where a farmer's flood claim goes in the inspection order
    verify(card)                re-derive a card's receipt

A check is a dict with id, unit_id, stratum (0 the map shows the plot dry, 1 flooded) and flooded.

Every unit always gets a call. Until 12 checks are in, the number planned for one visit, it is the raw map
call: on synthetic villages a handful of checks made more wrong calls than the map alone. From then on each map group's
flooded rate is p_h = (k_h + m f_h) / (n_h + m), where f_h is the map's own rate in that group, and the
unit's share is sum_h W_h p_h. m comes from layer 3. This is a quick update that assumes the checked plots
were picked at random within each map group; layer 3 stays the estimator of record.
"""
import hashlib
import json
import math
import pathlib

DATA = json.loads((pathlib.Path(__file__).parent / "data.json").read_text(encoding="utf-8"))
TAU, M, MAP_SD = DATA["tau"], DATA["m"], DATA["map_sd"]
ENOUGH = 12                                   # checks before they replace the map call
UNITS = {u["id"]: u for u in DATA["units"]}


def _hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _receipt(inputs, output):
    return _hash({"inputs": inputs, "output": output})[:16]


def estimate(W, f, k=(0, 0), n=(0, 0)):
    """Flooded share and its standard error from map groups (weights W, map rates f) and checks (k flooded of n)."""
    if sum(n) < ENOUGH:
        return sum(W[h] * f[h] for h in (0, 1)), MAP_SD
    p = [(k[h] + M * f[h]) / (n[h] + M) for h in (0, 1)]
    share = sum(W[h] * p[h] for h in (0, 1))
    return share, max(math.sqrt(sum(W[h] ** 2 * p[h] * (1 - p[h]) / (n[h] + M + 1) for h in (0, 1))), 1e-3)


def card(unit_id, checks=()):
    u = UNITS[unit_id]
    mine = [c for c in checks if c["unit_id"] == unit_id]
    n = [sum(c["stratum"] == h for c in mine) for h in (0, 1)]
    k = [sum(c["stratum"] == h and bool(c["flooded"]) for c in mine) for h in (0, 1)]
    share, sd = estimate(u["W"], u["f"], k, n)
    p_above = 0.5 * (1 + math.erf((share - TAU) / (sd * math.sqrt(2))))
    above = share > TAU
    inputs = {"unit": u, "tau": TAU, "m": M, "map_sd": MAP_SD, "checks": sorted(c["id"] for c in mine), "k": k, "n": n}
    output = {"call": "above" if above else "below", "share": round(share, 4), "p_above": round(p_above, 4),
              "p_right": round(p_above if above else 1 - p_above, 4),
              "low": round(max(0.0, share - 1.96 * sd), 4), "high": round(min(1.0, share + 1.96 * sd), 4)}
    return {"id": unit_id, "area": u["area"], "lat": u["lat"], "lon": u["lon"], "evidence": u["evidence"],
            "n_checks": len(mine), **output, "inputs": inputs, "receipt": _receipt(inputs, output)}


def verify(c):
    keys = ("call", "share", "p_above", "p_right", "low", "high")
    return _receipt(c["inputs"], {k: c[k] for k in keys}) == c["receipt"]


def units(checks=()):
    by = {}
    for c in checks:
        by.setdefault(c["unit_id"], []).append(c)
    return sorted((card(i, by.get(i, ())) for i in UNITS), key=lambda c: (c["p_right"], c["id"]))


def routes():
    return DATA["routes"]


def claim(unit_id, plot_ha, checks=()):
    """Orders inspections only. It never rejects a claim, and claims never enter the unit's share."""
    if not plot_ha > 0:
        raise ValueError("plot_ha must be positive")
    p = card(unit_id, checks)["share"]
    small = plot_ha < 0.5                     # about 12 radar pixels, too small to trust the map on its own
    return {"unit_id": unit_id, "chance_flooded": p, "inspect_priority": round((1 - p) * (0.5 if small else 1.0), 3),
            "weight": "low, plot is small for the radar" if small else "normal"}
