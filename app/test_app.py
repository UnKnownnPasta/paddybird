"""python -m pytest app. Uses SQLite, or Postgres when TEST_DATABASE_URL is set (CI runs both)."""
import copy
import os
import uuid

import pytest
from fastapi.testclient import TestClient

import server
import tool

AUTH = {"Authorization": "Bearer secret-1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    for name in ("DATABASE_URL", "VERCEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PADDYBIRD_CODES", "Officer 1:secret-1,Officer 2:secret-2")
    monkeypatch.setenv("PADDYBIRD_SQLITE", str(tmp_path / "t.db"))
    if os.getenv("TEST_DATABASE_URL"):
        monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
        with server.database() as run:
            run("DELETE FROM checks")
    return TestClient(server.app)


def check(**kw):
    return {"id": str(uuid.uuid4()), "unit_id": "G0303", "stratum": 1, "flooded": True, "checked_at": "2026-12-29T10:00:00Z", **kw}


def test_every_unit_has_a_call_and_a_valid_receipt():
    cards = tool.units()
    assert len(cards) == len(tool.UNITS) == 70
    for c in cards:
        assert c["call"] in ("above", "below") and 0.5 <= c["p_right"] <= 1 and tool.verify(c)
        assert (c["evidence"].startswith("Simulated")) == (c["area"] == "godavari")
    changed = copy.deepcopy(cards[0])
    changed["share"] += 0.01
    assert not tool.verify(changed)


def test_no_checks_is_the_raw_map_call():
    for u in tool.DATA["units"]:
        raw = sum(w * f for w, f in zip(u["W"], u["f"]))
        assert tool.card(u["id"])["call"] == ("above" if raw > tool.TAU else "below")


def test_checks_move_only_their_own_map_group():
    W, f = [0.8, 0.2], [0.1, 0.7]
    base, _ = tool.estimate(W, f)
    wet, sd = tool.estimate(W, f, k=[0, 12], n=[0, 12])
    assert base < wet <= base + W[1] * (1 - f[1])          # wet checks in the small group cannot swamp the unit
    assert tool.estimate(W, f, k=[1, 0], n=[1, 0]) == (base, tool.MAP_SD)      # one tap never overrides the map
    assert tool.estimate(W, f, k=[0, 60], n=[60, 60])[1] < sd


def test_claim_orders_and_never_rejects():
    big, small = tool.claim("G0303", 1.0), tool.claim("G0303", 0.2)
    assert 0 < small["inspect_priority"] < big["inspect_priority"] <= 1
    with pytest.raises(ValueError):
        tool.claim("G0303", 0)


def test_saving_updates_the_unit_and_resending_does_not_double_count(client):
    before = {u["id"]: u for u in client.get("/api/today").json()["units"]}["G0303"]
    body = check(flooded=False, stratum=0)
    for _ in range(2):
        assert client.post("/api/checks", json=body, headers=AUTH).status_code == 200
    after = {u["id"]: u for u in client.get("/api/today").json()["units"]}["G0303"]
    assert after["n_checks"] == 1 and after["share"] == before["share"] and tool.verify(after)
    saved = client.get("/api/checks", headers=AUTH).json()
    assert len(saved) == 1 and saved[0]["officer"] == "Officer 1"


def test_private_fields_stay_private(client):
    client.post("/api/checks", json=check(lat=16.123456, lon=82.0), headers=AUTH)
    public = client.get("/api/today").text
    assert "16.123456" not in public and "Officer 1\"" not in str(client.get("/api/today").json()["units"])


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer "}])
def test_codes_are_required(client, monkeypatch, headers):
    assert client.post("/api/checks", json=check(), headers=headers).status_code == 401
    assert client.get("/api/checks", headers=headers).status_code == 401
    monkeypatch.setenv("PADDYBIRD_CODES", "")
    assert client.post("/api/checks", json=check(), headers=headers).status_code == 401


@pytest.mark.parametrize("bad", [{"unit_id": "nope"}, {"stratum": 2}, {"id": "x"}, {"lat": 91}, {"checked_at": "2026-12-29"}])
def test_bad_input_is_refused(client, bad):
    assert client.post("/api/checks", json=check(**bad), headers=AUTH).status_code == 422


def test_vercel_without_a_database_refuses_to_save(client, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    assert client.get("/api/today").status_code == 200
    assert client.get("/api/health").json()["storage"] == "none"
    assert client.post("/api/checks", json=check(), headers=AUTH).status_code == 503


def test_app_shell_is_served(client):
    for path in ("/", "/app.js", "/style.css", "/sw.js", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/vendor/leaflet.js", "/map.json"):
        assert client.get(path).status_code == 200, path
    drawn = client.get("/map.json").json()
    assert set(drawn["units"]) == set(tool.UNITS) and len(drawn["routes"]) == len(tool.routes())
    for chip in drawn["flood"]:
        assert client.get(f"/flood/{chip}.png").status_code == 200, chip
