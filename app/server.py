"""Paddybird backend: the tool's functions over HTTP, plus one table of field checks.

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
import os
import pathlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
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
