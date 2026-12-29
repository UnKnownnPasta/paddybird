# Going live

Status: the map is live at https://paddybird.vercel.app, deployed by hand with the Vercel CLI from `app/`. Still to do: the database, officer codes and automatic deployment (steps 2 to 6).

## What runs where

```
phone (web app, installable) --> Vercel: map files from the CDN, app/server.py as one Python function --> Neon Postgres: one table, checks
             \--> OpenStreetMap tiles (background map only)
```

| Choice | Why |
|---|---|
| Web app added to the home screen, not an app-store app | One codebase, no store review, works offline after the first visit |
| Vercel Hobby | Detects FastAPI by itself, deploys from GitHub, free. For non-commercial use only |
| Neon Postgres, free plan | Vercel functions have no lasting disk. Neon sleeps when idle and wakes on the next request |
| No containers, queue or login service | One function, one table and a few officers do not need them |

The heavy work (layers 1 to 4) stays in the notebooks. `app/build_data.py` turns their results into `app/data.json` and `app/static/map.json`, which are committed. The live app never loads a model.

## First deployment

1. Vercel: done by hand for now. For automatic deployment, merge to `main`, then connect the GitHub repository to the `paddybird` project and set **Root Directory** to `app`. Without a database the site shows the map and refuses to save checks.
2. Vercel Marketplace: accept Neon's terms, add Neon (free plan, region `sin1`, the same as the function) and connect it to the **Production** environment only. This sets `DATABASE_URL`, which takes effect on the next deployment. Previews then have no database, so a test can never write to real data.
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
| Map tiles | OpenStreetMap's public server is for light use. Switch to a paid tile provider before a wide launch |

## Before officers rely on it

A public demo can go live now. Real field use cannot, until these are done:

1. **One area with both a real flood map and routes.** Today "Radar" is a past flood with no routes, and "Simulated" has real roads but a simulated flood.
2. **Plot locations.** Layer 4 plans how many plots to check in each unit, not which ones. The app cannot yet send an officer to a given plot.
3. **Random plots.** The update assumes plots are picked at random within each map group. Plots picked for convenience will bias the call.
4. **Real field checks to test against.** Accuracy so far rests on hand labels, not field visits.
5. **Real road closures.** Flooded roads on the map are simulated.
