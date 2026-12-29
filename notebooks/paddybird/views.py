"""Two plots for the live demo notebook: unit calls on a map, and day routes over the road graph."""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

ABOVE, BELOW, FLOOD_BLUE, ROAD_GREY = "#2b6cb0", "#2f855a", "#1f5fbf", "#c4c9d2"
OFFICER_COLORS = ("#c53030", "#6b46c1", "#d69e2e", "#2c7a7b")


def plot_unit_map(units: pd.DataFrame, ax=None, tau: float = 0.25, title: str = "", highlight: Optional[str] = None):
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    if ax is None:
        _, ax = plt.subplots(figsize=(6.4, 5))
    half = units["half"].to_numpy() if "half" in units else np.full(len(units), 0.02)
    for (r, h) in zip(units.itertuples(), half):
        call = "above" if r.theta > tau else "below"
        right = r.P_u if call == "above" else 1 - r.P_u
        ax.add_patch(Rectangle((r.lon - h, r.lat - h), 2 * h, 2 * h, facecolor=ABOVE if call == "above" else BELOW,
                               alpha=0.25 + 0.65 * (right - 0.5) / 0.5, edgecolor="k" if r.unit_id == highlight else "white",
                               lw=2.5 if r.unit_id == highlight else 1))
        if len(units) <= 40:
            lbl = str(r.unit_id) if len(str(r.unit_id)) <= 10 else str(r.unit_id).replace("_u", "\nu")
            ax.text(r.lon, r.lat, f"{lbl}\n{100 * r.theta:.0f}%  P={r.P_u:.2f}", ha="center", va="center", fontsize=6)
        else:
            ax.text(r.lon, r.lat, f"{r.unit_id}", ha="center", va="center", fontsize=5)
    pad = float(np.max(half)) * 1.2
    ax.set_xlim(units.lon.min() - pad, units.lon.max() + pad); ax.set_ylim(units.lat.min() - pad, units.lat.max() + pad)
    ax.set_aspect("equal")
    if "schematic" in units and bool(units["schematic"].any()):          # schematic layout, not map coordinates
        ax.set_xticks([]); ax.set_yticks([]); ax.set_xlabel("schematic layout (not to scale)")
    else:
        ax.set_xlabel("longitude"); ax.set_ylabel("latitude")
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(color=ABOVE, label=f"call: above {tau:.0%}"), Patch(color=BELOW, label=f"call: below {tau:.0%}")],
              loc="upper left", fontsize=8, framealpha=.9)
    ax.set_title(title or "Unit calls (shade = probability the call is right)", fontsize=10)
    return ax


def plot_route_view(nodes: pd.DataFrame, edges: pd.DataFrame, routes: list, units: Optional[pd.DataFrame] = None,
                    ax=None, title: str = "", depot: Optional[int] = None):
    """Officer day routes over the road graph. Flooded roads in blue, dry roads grey, one colour per officer."""
    import matplotlib.pyplot as plt
    if ax is None:
        _, ax = plt.subplots(figsize=(6.4, 5.4))
    xy = nodes.set_index("node")[["lon", "lat"]]
    for e in edges.itertuples():
        if e.a in xy.index and e.b in xy.index:
            (x0, y0), (x1, y1) = xy.loc[e.a], xy.loc[e.b]
            ax.plot([x0, x1], [y0, y1], color=FLOOD_BLUE if e.flooded else ROAD_GREY, lw=2.6 if e.flooded else 0.9, zorder=1)
    if units is not None:
        ax.scatter(units.lon, units.lat, c=np.minimum(units.P_u, 1 - units.P_u), cmap="Oranges", vmin=0, vmax=0.5,
                   s=60, edgecolor="k", lw=.5, zorder=4)
        uxy = units.set_index("unit_id")[["lon", "lat"]]
    for i, r in enumerate(routes):
        col = OFFICER_COLORS[i % len(OFFICER_COLORS)]
        pts = [tuple(xy.loc[n]) for n in r.get("nodes", []) if n in xy.index]
        if not pts and units is not None:
            pts = [tuple(uxy.loc[s]) for s in r.get("stops", []) if s in uxy.index]
        if pts:
            jit = (i - (len(routes) - 1) / 2) * 0.0012
            ax.plot([p[0] + jit for p in pts], [p[1] + jit for p in pts], color=col, lw=2.2, zorder=3,
                    label=f"{r['officer']}: {len(r.get('stops', []))} stops" + (f", {r['minutes']:.0f} min" if r.get("minutes") else ""))
        if units is not None:
            for k, s in enumerate(r.get("stops", [])):
                if s in uxy.index:
                    ax.annotate(f"{k + 1}", uxy.loc[s], xytext=(4, 4), textcoords="offset points", color=col, fontsize=8, weight="bold")
    d = depot if depot is not None else (routes[0]["nodes"][0] if routes and routes[0].get("nodes") else None)
    if d is not None and d in xy.index:
        ax.scatter(*xy.loc[d], marker="s", c="k", s=70, zorder=5, label="depot")
    ax.plot([], [], color=FLOOD_BLUE, lw=2.6, label="flooded road"); ax.plot([], [], color=ROAD_GREY, lw=0.9, label="dry road")
    ax.legend(fontsize=7, loc="lower right", framealpha=.9)
    ax.set_aspect("equal"); ax.set_xticks([]); ax.set_yticks([])
    ax.set_title(title or "Officer day routes (blue = flooded roads; dot shade = chance the call is wrong)", fontsize=10)
    return ax
