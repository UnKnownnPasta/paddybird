# The five layers

Paddybird turns a flood map and a small, routed field sample into a per-unit call ("flooded or not", with a confidence). Each layer is one notebook in `notebooks/`, and layers pass files to each other under `notebooks/artifacts/layerN/` (see `notebooks/README.md`).

```
 5  TOOL            what officers and field staff touch
 4  FIELD PLANNING  which checks, which roads                       (algorithm)
 3  ESTIMATION      unit number, always-answered call, P_u          (algorithm)
 2  MAPPING         calibrated flooded-cropland probability per pixel
 1  DATA + PLATFORM scenes, chips, units, roads, receipts
```

| Layer | Notebook | What it does | Tested how |
|---|---|---|---|
| 1 Data and platform | `01_data_platform.ipynb` | Sen1Floods11 chips with an event-level split, STAC scene search and window reads, units, OpenStreetMap road graph, receipts that store survey inclusion probabilities, revisit-gap model | Leakage assertion: no event in two splits |
| 2 Mapping | `02_mapping.ipynb` | SAR water threshold, boosted pixel model, fusion per land cover, calibration, cropland mask, semi-synthetic submergence duration | Test events scored once; Otsu baseline beside every model |
| 3 Estimation | `03_estimation.ipynb` | Stratified, shrunk, prediction-powered estimate of each unit's flooded share; always-answered call `[theta_u > 0.25]` with `P_u = Phi((theta_u - 0.25) / s_u)`; cluster-robust variance; Horvitz-Thompson and Hajek weights | Monte Carlo over check draws on test units; map-only and checks-only baselines |
| 4 Field planning | `04_field_planning.ipynb` | Next check = largest expected drop in wrong calls; flood-aware routing (Dijkstra on a flood-priced road graph, gain per extra minute); randomised village selection with known inclusion probabilities | Fixed-seed scenarios, tuning seeds kept apart from evaluation seeds |
| 5 Tool | `05_tool.ipynb` | Five plain functions in `app/tool.py`: unit calls, one unit's card with receipt hash, day routes, farmer-claim order, receipt check (the last two have no button in the app). The phone map in `app/` runs layers 1, 2 (predictor 1 only), 3 (map call, then the simple update once 12 checks are in) and 4 (one officer, one day, real roads closed by the live flood map) on any field in India, shows each layer as it works, and records field checks at the route's stops | Assertions on receipts and call coverage; `app/test_app.py`, `app/test_live.py` |
| Demo | `06_live_region_demo.ipynb` | Live Sentinel-1 scenes over an Indian paddy district, run through the chain | No field ground truth, so no accuracy claim |

## Decisions that hold across layers

- **No abstain state.** Every unit gets a call; `P_u` carries the uncertainty. A unit with no field checks keeps the raw map call, and the app keeps it until 12 checks are in. The app and the planner use two map groups (dry, flooded) where layer 3 uses three.
- **Events, not tiles, are split.** Fit on train and validation events, score test events once.
- **Paddy is a proxy.** The mask is ESA WorldCover cropland. There is no paddy label in the chips.
- **Field checks are simulated** from hand labels. No officers or trips were observed.
