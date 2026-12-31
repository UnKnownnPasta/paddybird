# Going live

Status: the map is live at https://paddybird.vercel.app, deployed by hand with the Vercel CLI from `app/`. Still to do: the database, officer codes and automatic deployment (steps 2 to 6).

## What runs where

```
phone (web app, installable) --> Vercel: map files from the CDN, app/server.py as one Python function --> Neon Postgres: one table, checks
             |                                                                             \--> Planetary Computer (Sentinel-1) and ESA WorldCover, and OpenFreeMap (roads), for Live
             \--> OpenStreetMap and EOX Sentinel-2 cloudless tiles (background map only)
```

| Choice | Why |
|---|---|
| Web app added to the home screen, not an app-store app | One codebase, no store review, works offline after the first visit |
| Vercel Hobby | Detects FastAPI by itself, deploys from GitHub, free. For non-commercial use only |
| Neon Postgres, free plan | Vercel functions have no lasting disk. Neon sleeps when idle and wakes on the next request |
| No containers, queue or login service | One function, one table and a few officers do not need them |

The heavy work (layers 1 to 4) stays in the notebooks. `app/build_data.py` turns their results into `app/data.json` and `app/static/map.json`, which are committed. That feeds the Simulated and Radar views.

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

Measured on the live site on 2026-12-30 from one laptop in India, six fields: 0.9 to 2.6 s for the whole answer, the slowest being a cold start. Each run reads about 14 MB out of about 7.5 GB.

What the answer rests on:

- It is the radar-only rule, not the full layer 2 model: no boosted model, fusion or calibration step. Against hand labels on the training and validation events, the call was wrong for 7.5% of 268 squares of 1.28 km and 9.4% of 170 squares of 500 m. The error bar comes from the same squares. On the India test event, which set nothing here, the call was wrong for 18% of 39 squares and missed 7 of the 12 flooded ones, so "sure" is too confident there.
- Those labels have no before image, so what the before and after comparison adds has not been measured.
- **Standing water is not always damage.** Paddy is transplanted into flooded fields, mostly in June to August, and radar cannot tell that water from a flood.
- The before image must be dry. Where fields are irrigated in March and April, flooding is under-counted.
- Not everything is flooded. On 2026-12-31, 30 random places in ten farming regions were run for three dates: 0 of 30 were called flooded on 31 May, 3 of 30 on 15 August and 3 of 30 on 30 December. Nobody has checked these on the ground. One of them, in the Rajasthan desert in December, is very likely a false alarm: dry sand is as dark as water in radar.
- In the route, the roads and their flooding are real and live. The officer is not: the day starts at the junction nearest the tap on the largest connected stretch of open road. Live plans the visits but cannot save their checks yet. A road counts as flooded when its wettest stretch of about 100 m scores 0.7 or more, so a raised road beside water can be closed by mistake. How well this works on real roads has not been measured. The paper's routing results are on a simulated flood.
- "Wrong calls expected" is the planner's own estimate, not a measured result.
- Roads are OpenStreetMap's, read from OpenFreeMap's vector tiles, which are free for apps and need no key. In five test places the connected road length was within 3% of the full OpenStreetMap data used in layer 1, or 0.3 km in a desert with 3 km of road. The tiles merge small road classes, so those all get 20 km/h. The public Overpass server that layer 1 uses refuses requests from this site, so it is not used live.
- The squares that keep some cropland can still hold water that is always there. Unchanged dark ground scores about 20%, close enough to the 25% line to be marked as in doubt.
- Limits: a box around India, which also takes in neighbouring countries and sea, 10 fields a minute per address and 4 at once in each server process.

## First deployment

1. Vercel: done by hand for now. For automatic deployment, merge to `main`, then connect the GitHub repository to the `paddybird` project and set **Root Directory** to `app`. Without a database the site shows the map and refuses to save checks.
2. Vercel Marketplace: accept Neon's terms, add Neon (free plan, region `fra1`, the same as the function, which sits near the satellite archive in Europe) and connect it to the **Production** environment only. This sets `DATABASE_URL`, which takes effect on the next deployment. Previews then have no database, so a test can never write to real data.
3. Vercel settings, Production only: `PADDYBIRD_CODES`, as `Officer 1:code,Officer 2:code`. Make each code with `python -c "import secrets; print(secrets.token_urlsafe(16))"`.
4. GitHub, repository variable `APP_URL`: the production address, no slash at the end.
5. GitHub, protect `main`: require the `app` and `notebook` checks to pass.
6. On a real phone: open the site, add it to the home screen, save a check in flight mode, reconnect and watch it send.

The table is created on first use.

## CI/CD

| When | What happens |
|---|---|
| Pull request | `app` tests on SQLite and Postgres. `notebook` runs layer 5 and fails if `data.json` is out of date. Vercel builds a preview |
| Merge to `main` | Vercel deploys to production |
| Production deployment done | `live` calls `/api/health` and fails if the site or the database is down |
| Rollback | Vercel, Deployments, pick the last good one, Instant Rollback. Checks are in Neon and are not touched |

Vercel deploys `main` without waiting for the tests, so step 5 is what keeps a failing change out.

Notebooks 01 to 04 and 06 are not in CI: 04 takes about 10 minutes and 06 needs live satellite services. Run them by hand with `notebooks/run_all.py`.

## Security and privacy

- Reading the map is public. Saving or exporting checks needs an officer code, sent over HTTPS and compared in constant time.
- The code is kept in the phone's browser storage. For a lost phone, change that officer's code in Vercel and redeploy.
- There is no limit on wrong guesses, so codes must be long and random (step 3), not chosen by hand.
- Location is attached only while the location button is on. Officer names and locations never appear in the public data.
- Farmer names are not collected.
- `/api/checks` exports real locations. Never commit that file: this repository is public.

## Running it

| Need | How |
|---|---|
| Is it up? | A free uptime monitor on `/api/health` |
| Errors | Vercel function logs |
| Backup | `pg_dump` from Neon after each field day, kept off GitHub. Check how far back the free plan can restore before relying on it |
| Send checks to layer 3 | `GET /api/checks` with an officer code |
| Cost | 0 within the free limits. Commercial or government use needs a paid Vercel plan |
| Map tiles | OpenStreetMap's public server is for light use, and the EOX satellite background is free for non-commercial use only. Switch to a paid tile provider before a wide launch |

## Before officers rely on it

A public demo can go live now. Real field use cannot, until these are done:

1. **One area with a real flood map, routes and saved checks.** "Live" has a real map and real roads but cannot save checks. "Radar" has no routes, and "Simulated" has a simulated flood.
2. **Plot locations.** Layer 4 plans how many plots to check in each unit, not which ones. The app cannot yet send an officer to a given plot.
3. **Random plots.** The update assumes plots are picked at random within each map group. Plots picked for convenience will bias the call.
4. **Tell transplanting water from flood water** in the Live view.
5. **Real field checks to test against.** Accuracy so far rests on hand labels, not field visits.
6. **Real road closures.** In "Simulated" the flooded roads are simulated. In "Live" they are read from the flood map and nobody has checked them on the ground.
