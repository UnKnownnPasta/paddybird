"""Paddybird backend: the tool's functions over HTTP, plus one table of field checks.

    POST /api/live      analyse any field in India now; one JSON event per line, as they happen (public, limited)
    GET  /api/ready     wake the live analysis before anyone taps; one JSON event per line (public)
    GET  /api/today     areas, every unit's card, routes (public)
    POST /api/checks    save one field check (officer code)
    GET  /api/checks    all checks, for layer 3 (officer code)
    GET  /api/health    is the data loaded and the database reachable

Settings:
    DATABASE_URL        Postgres. Without it a local SQLite file is used, except on Vercel, where the
                        disk is temporary, so saving is refused instead of losing data.
    PADDYBIRD_CODES     "Officer 1:code,Officer 2:code". Without it nobody can save or read checks.
"""
import hmac
import json
import os
import pathlib
import sqlite3
import threading
import time
import zlib
from collections import deque
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field

import tool

HERE = pathlib.Path(__file__).parent
COLUMNS = "id, unit_id, stratum, flooded, lat, lon, checked_at, officer, received_at"
TABLE = """CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY, unit_id TEXT NOT NULL, stratum INTEGER NOT NULL, flooded INTEGER NOT NULL,
    lat DOUBLE PRECISION, lon DOUBLE PRECISION, checked_at TEXT NOT NULL, officer TEXT NOT NULL, received_at TEXT NOT NULL)"""

app = FastAPI(title="Paddybird", docs_url=None, redoc_url=None)


def storage():
    return "postgres" if os.getenv("DATABASE_URL") else "none" if os.getenv("VERCEL") else "sqlite"


@contextmanager
def database():
    """Yields run(sql, values) -> cursor. Commits on success, rolls back on error, always closes."""
    kind = storage()
    if kind == "none":
        raise HTTPException(503, "No database is configured, so checks cannot be saved.")
    if kind == "postgres":
        import psycopg
        con = psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10, prepare_threshold=None)
    else:
        con = sqlite3.connect(os.getenv("PADDYBIRD_SQLITE", HERE / "checks.db"))
    try:
        with con:
            # ponytail: one table, created on demand; add a migration tool when a column first changes
            con.execute(TABLE)
            yield lambda sql, values=(): con.execute(sql.replace("?", "%s") if kind == "postgres" else sql, values)
    finally:
        con.close()


def read_checks():
    if storage() == "none":
        return []
    names = COLUMNS.split(", ")
    with database() as run:
        return [dict(zip(names, row)) for row in run(f"SELECT {COLUMNS} FROM checks ORDER BY received_at, id").fetchall()]


def officer(authorization: Annotated[str, Header()] = ""):
    given = authorization.removeprefix("Bearer ").strip().encode()
    name = None
    for pair in os.getenv("PADDYBIRD_CODES", "").split(","):
        who, _, code = pair.partition(":")
        if code.strip() and hmac.compare_digest(code.strip().encode(), given):
            name = who.strip()
    if not name:
        raise HTTPException(401, "Officer code not recognised.")
    return name


class Check(BaseModel):
    id: UUID                                    # made on the phone, so a re-sent check is saved once
    unit_id: str = Field(max_length=64)
    stratum: Annotated[int, Field(ge=0, le=1)]
    flooded: bool
    checked_at: AwareDatetime
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)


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


class Grid(BaseModel):
    west: float = Field(ge=0, le=1_000_000)
    north: float = Field(ge=0, le=10_000_000)
    code: str = Field(pattern=r"^EPSG:326(4[2-7])$")        # the map zones that cover India
    pixels: str = Field(max_length=200_000)


class Trip(BaseModel):
    lat: float = Field(ge=6, le=38)
    lon: float = Field(ge=67, le=98)
    grid: Grid
    elements: list[dict] = Field(max_length=60_000)          # OpenStreetMap nodes and ways


@app.post("/api/route")
def live_route(trip: Trip, request: Request):
    """Layer 4: the drive, from the flood map /api/live made and the roads the browser read. Nothing is stored."""
    allow("route " + (request.headers.get("x-real-ip") or (request.client.host if request.client else "?")))
    if not _running.acquire(blocking=False):
        raise HTTPException(429, "Busy. Try again in a few seconds.", {"Retry-After": "5"})
    try:
        begin = time.perf_counter()
        import live
        import route
        try:
            day = route.plan(*route.unpack(trip.grid.model_dump()), trip.lat, trip.lon, trip.elements, live.share_sd(1000))
        except (KeyError, TypeError, ValueError, IndexError, OverflowError, zlib.error):
            raise HTTPException(422, "These roads could not be read.")
        return {**day, "ms": round(1000 * (time.perf_counter() - begin), 1)}
    finally:
        _running.release()


@app.get("/api/today")
def today():
    return {"tau": tool.TAU, "areas": tool.DATA["areas"], "units": tool.units(read_checks()), "routes": tool.routes()}


@app.post("/api/checks")
def save_check(c: Check, who: Annotated[str, Depends(officer)]):
    if c.unit_id not in tool.UNITS:
        raise HTTPException(422, "Unknown unit.")
    row = (str(c.id), c.unit_id, c.stratum, int(c.flooded), c.lat, c.lon, c.checked_at.isoformat(), who,
           datetime.now(timezone.utc).isoformat())
    with database() as run:
        run(f"INSERT INTO checks ({COLUMNS}) VALUES ({', '.join('?' * len(row))}) ON CONFLICT (id) DO NOTHING", row)
    return {"saved": str(c.id)}


@app.get("/api/checks")
def list_checks(who: Annotated[str, Depends(officer)]):
    return read_checks()


@app.get("/api/health")
def health():
    return {"ok": True, "units": len(tool.UNITS), "storage": storage(), "checks": len(read_checks())}


app.mount("/", StaticFiles(directory=HERE / "static", html=True))
