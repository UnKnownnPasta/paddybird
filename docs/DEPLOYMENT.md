# Going live

Status: the map is live at https://paddybird.vercel.app, deployed by hand with the Vercel CLI from `app/`.

## What runs where

```
phone (web app, installable) --> Vercel: the page from the CDN, app/server.py as one Python function
             |                              \--> Planetary Computer (Sentinel-1), ESA WorldCover (cropland), OpenFreeMap (roads)
             \--> OpenStreetMap and EOX Sentinel-2 cloudless tiles (background map only)
```

| Choice | Why |
|---|---|
| Web app added to the home screen, not an app-store app | One codebase, no store review |
| Vercel Hobby | Detects FastAPI by itself, deploys from GitHub, free. For non-commercial use only |
| No database, accounts or officer codes | Field checks stay on the phone that made them, so there is nothing to store or protect on a server |
| One screen | Earlier versions had two more tabs, a simulated flood and a past test flood. They are now only in the notebooks |

## The screen

- **Tap a field**, or type `latitude, longitude` in the box at the top left. It also takes a Google Maps link to a place. The globe at the bottom left opens the same place in Google Maps.
- **Tap a numbered stop** on the route to record field checks. Each ring is a plot: its colour is what the map says, its middle is what the officer found. Twelve checks are planned per stop. Until all twelve are in, the square keeps the map's call; then the call uses map and checks together, with the same formula as `tool.estimate`.
- Checks are kept in the phone's browser storage and a reload brings the route back. They are not sent anywhere and cannot be exported yet.

## Live view

Tap any field in India. `app/live.py` finds the newest Sentinel-1 image up to the chosen day and a March or April image from the same orbit, reads only the tiles over a 5 km window, and runs layer 2's predictor 1 (`app/water.py`, a copy that `build_data.py` refreshes). Results stream to the phone as they happen, with the time to first byte and total time of every step, and the size and quality figures of every image.

The panel is laid out before anything runs, one card per layer, and each card starts when the server says that layer started:

| Card | What runs |
|---|---|
| Start | Loads the engine, opens the image catalogue, gets the pass to read images. Runs when the page opens (`GET /api/ready`), so the first tap does not wait for it |
| 1 Data | Finds the two radar dates, reads four radar images and the cropland map, puts them on one 20 m grid in decibels |
| 2 Map | Layer 2's predictor 1. Shows the flood map, and the brightness of the pixels with the line below which they count as water |
| 3 Estimate | The flooded share, the call against 25% and the chance the call is right, with a receipt. No field checks, so this is the raw map call, not layer 3's full estimator |
| 4 Route | Splits the 5 km around the tap into 25 squares of 1 km. If every call is 90% sure or more, or there is no cropland, it plans no visit and says why. Otherwise it reads the OpenStreetMap roads, closes the ones the flood map shows under water, and plans one officer's 4 hour day with layer 4's own code (`app/layers/`, copies that `build_data.py` refreshes): the doubtful squares with the largest expected drop in wrong calls per extra minute. Comes after the answer and never delays it |

Measured on the live site on 2026-12-31 from one laptop in India, six places: 0.9 to 1.5 s for the answer. With the route it took 0.9 to 2.2 s, except in Mumbai, where nearly 500 km of roads made it 6.1 s. Each run reads about 14 MB out of about 7.5 GB.

What the answer rests on:

- It is the radar-only rule, not the full layer 2 model: no boosted model, fusion or calibration step. Against hand labels on the training and validation events, the call was wrong for 7.5% of 268 squares of 1.28 km and 9.4% of 170 squares of 500 m. The error bar comes from the same squares. On the India test event, which set nothing here, the call was wrong for 18% of 39 squares and missed 7 of the 12 flooded ones, so "sure" is too confident there.
- Those labels have no before image, so what the before and after comparison adds has not been measured.
- **Standing water is not always damage.** Paddy is transplanted into flooded fields, mostly in June to August, and radar cannot tell that water from a flood.
- The before image must be dry. Where fields are irrigated in March and April, flooding is under-counted.
- Not everything is flooded. On 2026-12-31, 30 random places in ten farming regions were run for three dates: 0 of 30 were called flooded on 31 May, 3 of 30 on 15 August and 3 of 30 on 30 December. Nobody has checked these on the ground. One of them, in the Rajasthan desert in December, is very likely a false alarm: dry sand is as dark as water in radar.
- In the route, the roads and their flooding are real and live. The officer is not: the day starts at the junction nearest the tap on the largest connected stretch of open road. A road counts as flooded when its wettest stretch of about 100 m scores 0.7 or more, so a raised road beside water can be closed by mistake. How well this works on real roads has not been measured. The paper's routing results are on a simulated flood.
- "Wrong calls expected" is the planner's own estimate, not a measured result.
- Roads are OpenStreetMap's, read from OpenFreeMap's vector tiles, which are free for apps and need no key. In five test places the connected road length was within 3% of the full OpenStreetMap data used in layer 1, or 0.3 km in a desert with 3 km of road. The tiles merge small road classes, so those all get 20 km/h. The public Overpass server that layer 1 uses refuses requests from this site, so it is not used live.
- The squares that keep some cropland can still hold water that is always there. Unchanged dark ground scores about 20%, close enough to the 25% line to be marked as in doubt.
- Limits: a box around India, which also takes in neighbouring countries and sea, 10 fields a minute per address and 4 at once in each server process.

## Deploying

- By hand: `vercel deploy --prod` from `app/`.
- Automatic (not set up): merge to `main`, connect the GitHub repository to the `paddybird` project and set **Root Directory** to `app`. Protect `main` so the `app` and `notebook` checks must pass, because Vercel does not wait for them. Set the GitHub variable `APP_URL` to the production address so `live` can check it after each deployment.
- Rollback: Vercel, Deployments, pick the last good one, Instant Rollback.

Notebooks 01 to 04 and 06 are not in CI: 04 takes about 10 minutes and 06 needs live satellite services. Run them by hand with `notebooks/run_all.py`.

## Security and privacy

- The site is public and stores nothing. The server sees the coordinates of the place asked for, and its logs are set not to record them.
- Checks, and the phone's position while the location button is on, stay in that phone's browser storage.
- Limits per address and per server process keep one visitor from using up the free plan.
- Map tiles: OpenStreetMap's public server is for light use, and the EOX satellite background is free for non-commercial use only. Switch to a paid tile provider before a wide launch.

## Before officers rely on it

A public demo is live. Real field use has to wait for these:

1. **A shared place for checks.** Today they stay on one phone.
2. **Plot locations.** Layer 4 plans how many plots to check in each square, not which ones. The app cannot yet send an officer to a given plot.
3. **Random plots.** The update assumes plots are picked at random within each map group. Plots picked for convenience will bias the call.
4. **Tell transplanting water from flood water.** The app only warns that it may be planting water, from June to August.
5. **Real field checks to test against.** Accuracy so far rests on hand labels, not field visits.
6. **Real road closures.** Flooded roads are read from the flood map and nobody has checked them on the ground.
