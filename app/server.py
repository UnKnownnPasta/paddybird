"""Paddybird backend: runs the four layers on the field someone taps, and serves the page.

    POST /api/live      analyse any field in India now; one JSON event per line, as they happen (public, limited)
    GET  /api/ready     wake the live analysis before anyone taps; one JSON event per line (public)
    GET  /api/health    is the server up

It stores nothing. Field checks stay on the phone that made them.
"""
import json
import os
import pathlib
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

HERE = pathlib.Path(__file__).parent

app = FastAPI(title="Paddybird", docs_url=None, redoc_url=None)


class Spot(BaseModel):
    lat: float = Field(ge=6, le=38)             # India. The dry season image is taken from March and April
    lon: float = Field(ge=67, le=98)
    day: date
    size_m: Literal[500, 1000, 3000]


# ponytail: limits live in one server process; add a Vercel firewall rate rule if the site gets busy
PER_MINUTE, AT_ONCE = 10, 4
_recent: dict[str, deque] = {}
_running = threading.BoundedSemaphore(AT_ONCE)


def allow(who):
    now = time.monotonic()
    for k in [k for k, v in _recent.items() if now - v[-1] > 60]:
        del _recent[k]
    seen = _recent.setdefault(who, deque(maxlen=PER_MINUTE))
    if len(seen) == PER_MINUTE and now - seen[0] < 60:
        raise HTTPException(429, "Too many fields in a minute. Wait a little.", {"Retry-After": "60"})
    seen.append(now)


def stream(events, done=lambda: None):
    """One JSON event per line. The first line goes out before the slow imports, so the page can show the start."""
    def lines():
        try:
            begin = time.perf_counter()
            yield json.dumps({"type": "server", "region": os.getenv("VERCEL_REGION", "local")}) + "\n"
            for e in ({"type": "layer", "n": 0, "state": "start", "at": 0}, {"type": "begin", "layer": 0, "name": "Engine", "at": 0}):
                yield json.dumps(e) + "\n"
            import live                          # here, so the map itself never waits for numpy and scipy
            yield json.dumps(live.timed("Engine", 0, time.perf_counter() - begin)) + "\n"
            for event in events(live, begin):
                yield json.dumps(event) + "\n"
        finally:
            done()

    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/api/ready")
def ready():
    return stream(lambda live, begin: live.prepare(begin))


@app.post("/api/live")
def live_field(spot: Spot, request: Request):
    today_india = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()
    if not date(2017, 5, 1) <= spot.day <= today_india:
        raise HTTPException(422, "Pick a day from May 2017 to today.")
    allow(request.headers.get("x-real-ip") or (request.client.host if request.client else "?"))
    if not _running.acquire(blocking=False):
        raise HTTPException(429, "Busy. Try again in a few seconds.", {"Retry-After": "5"})

    return stream(lambda live, begin: live.analyse(spot.lat, spot.lon, spot.day, spot.size_m, begin), _running.release)


@app.get("/api/health")
def health():
    return {"ok": True}


app.mount("/", StaticFiles(directory=HERE / "static", html=True))
