"""python -m pytest app"""
import copy
import json
import pathlib
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

import server
import tool

STATIC = pathlib.Path(server.__file__).parent / "static"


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


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_phone_updates_a_call_as_the_tool_does():
    page = (STATIC / "app.js").read_text(encoding="utf-8")
    rules = page[page.index("function estimate("):page.index("function verdict(")]
    W, f, k, n = [0.8, 0.2], [0.1, 0.7], [3, 4], [7, 5]
    out = subprocess.run(["node", "-e", f"{rules}; const [s, d] = estimate({W}, {f}, {k}, {n}, {tool.M}); console.log(JSON.stringify([s, d, above(1.2), above(-1.2)]))"],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == pytest.approx([*tool.estimate(W, f, k, n), 0.8849303, 0.1150697], abs=1e-6)


def test_the_page_keeps_the_browsers_own_names():
    """A top-level function called open or stop would silently replace the browser's."""
    page = (STATIC / "app.js").read_text(encoding="utf-8")
    ours = set(re.findall(r"^(?:async )?function (\w+)", page, re.M))
    assert not ours & {"open", "stop", "close", "print", "find", "focus", "blur", "fetch", "alert", "confirm", "prompt", "scroll", "status", "name"}
    assert not re.search(r"\brun\.stop = ", page)          # run.stop cancels the request in flight


def test_app_shell_is_served():
    client = TestClient(server.app)
    for path in ("/", "/app.js", "/style.css", "/sw.js", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/vendor/leaflet.js", "/api/health"):
        assert client.get(path).status_code == 200, path
