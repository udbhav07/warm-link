"""Cold-snap watcher, boost and extra runs (FR-7.6)."""

import json
from datetime import datetime, timedelta

import pytest

from conftest import ASSIGNMENT_NOW
from warmlink.allocation import coldsnap
from warmlink.allocation import run as runs
from warmlink.allocation.inputs import open_lines
from warmlink.matching.rules import IST
from warmlink.shared import db
from warmlink.shared.enums import RunTrigger
from warmlink.shared.models import DistrictColdSnap, Request


def ist(h: int, m: int = 0) -> datetime:
    return datetime(2026, 12, 21, h, m, tzinfo=IST)


@pytest.mark.parametrize(("tonight", "past", "snap"), [
    (4.0, 6.0, True),     # <= 4 C arm
    (9.0, 14.0, True),    # <= 10 C and 5 C below average
    (9.0, 13.0, False),   # only 4 C below
    (10.5, 20.0, False),  # above 10 C, however big the drop
])
def test_imd_rule(tonight, past, snap):
    assert coldsnap.is_snap(tonight, past) is snap


def test_snap_ends_at_48h_and_rearms_only_after_a_warm_check():
    row = DistrictColdSnap(pk="coldsnap#X", active=False)
    row = coldsnap.next_state(row, True, ist(6))
    assert row.active and row.started_at == ist(6)
    row = coldsnap.next_state(row, True, ist(6) + timedelta(hours=47))
    assert row.active
    row = coldsnap.next_state(row, True, ist(6) + timedelta(hours=48))
    assert not row.active and row.capped
    assert not coldsnap.next_state(row, True, ist(6) + timedelta(hours=51)).active  # still cold: stays off
    row = coldsnap.next_state(row, False, ist(6) + timedelta(hours=54))
    assert not row.capped and coldsnap.next_state(row, True, ist(6) + timedelta(hours=57)).active


@pytest.mark.parametrize(("at", "ok"), [
    (ist(5, 59), False), (ist(6), True), (ist(13), True), (ist(13, 1), False),
    (ist(17, 30), True), (ist(18, 1), False), (ist(22), False),
])
def test_window_is_6am_to_1pm_and_5_to_6pm(at, ok):
    assert coldsnap.in_window(at) is ok


@pytest.fixture
def weather(seeded, monkeypatch):
    started: list[list[str]] = []
    status = {"run": "started"}
    monkeypatch.setattr(coldsnap, "_start_run", lambda shelters: started.append(sorted(s.user_id for s in shelters)) or status["run"])
    monkeypatch.setattr(coldsnap, "_run_status", status, raising=False)
    temps = {"tonight": 3.0, "past": 8.0}
    monkeypatch.setattr(coldsnap, "forecast", lambda point, at: (temps["tonight"], temps["past"]))
    return started, temps


def test_watcher_starts_one_district_run_then_cools_down(weather):
    started, temps = weather
    assert coldsnap.check(ist(9)) == {"districts": 1, "active": 1, "runs": 1, "failed": 0}
    assert started == [["S1", "S2", "S3", "S4", "S5", "S6"]]
    assert coldsnap.active_districts() == {"Hyderabad"}
    coldsnap.check(ist(12))  # still cold, but within 12 h of the last extra run
    assert len(started) == 1
    temps["tonight"] = 15.0
    coldsnap.check(ist(15))
    assert coldsnap.active_districts() == set()


def test_no_extra_run_outside_the_window_but_the_snap_still_counts(weather):
    started, _ = weather
    coldsnap.check(ist(15))
    assert started == [] and coldsnap.active_districts() == {"Hyderabad"}


def test_a_forecast_failure_is_flagged_and_changes_nothing(weather, monkeypatch):
    monkeypatch.setattr(coldsnap, "forecast", lambda point, at: (_ for _ in ()).throw(OSError("timed out")))
    assert coldsnap.check(ist(9))["failed"] == 1
    status = db.table("Config").get_item(Key={"pk": coldsnap.WEATHER_KEY})["Item"]
    assert status["ok"] is False and "timed out" in status["errors"][0]
    assert coldsnap.active_districts() == set()


def test_boost_applies_to_blankets_and_sweaters_only_and_is_capped():
    r = Request.model_validate(json.loads(json.dumps({
        "shelterId": "S1", "requestId": "R1", "createdAt": ASSIGNMENT_NOW.isoformat(), "instructions": "x",
        "lines": [{"lineNo": 1, "category": "blankets", "size": "single", "qty": 2, "openQty": 2, "urgency": 4},
                  {"lineNo": 2, "category": "shirts", "size": "adult_m", "qty": 2, "openQty": 2, "urgency": 3},
                  {"lineNo": 3, "category": "sweaters", "size": "adult_m", "qty": 2, "openQty": 2, "urgency": 2}]})))
    lines = {l.line_no: l for l in open_lines([r], ASSIGNMENT_NOW, frozenset({"S1"}))}
    assert (lines[1].urgency, lines[1].cold) == (5, True)   # 4 + 2, capped at 5
    assert (lines[2].urgency, lines[2].cold) == (3, False)
    assert (lines[3].urgency, lines[3].cold) == (4, True)
    assert all(not l.cold for l in open_lines([r], ASSIGNMENT_NOW))  # no snap, no boost
    assert r.lines[0].urgency == 4  # the boost is never stored on the request


def test_a_cold_snap_run_says_so_and_covers_only_that_districts_islands(queues, monkeypatch):
    db.table("Config").put_item(Item=db.to_ddb(DistrictColdSnap(pk="coldsnap#Hyderabad", active=True, started_at=ASSIGNMENT_NOW).to_item()))
    assert runs.start(RunTrigger.COLD_SNAP, ASSIGNMENT_NOW, only_shelters={"nobody"})["instances"] == 0
    out = runs.start(RunTrigger.COLD_SNAP, ASSIGNMENT_NOW, only_shelters={"S1"})
    [msg] = queues("allocation")
    runs.run_instance(msg["runId"], msg["instance"])
    reasons = [o["reason"] for o in db.table("Orders").scan()["Items"]]
    assert out["instances"] == 1 and reasons
    assert any(r.startswith("cold-wave alert; ") for r in reasons)


def test_admin_simulate_starts_a_snap_and_a_run(weather):
    started, _ = weather
    assert coldsnap.simulate("Hyderabad", ist(15)) == {"district": "Hyderabad", "active": True, "run": "started"}
    assert started and coldsnap.active_districts() == {"Hyderabad"}
    assert coldsnap.simulate("Hyderabad", ist(23))["run"] == "quiet_hours"
    assert coldsnap.simulate("Nowhere", ist(15))["run"] == "no_shelters"


def test_a_locked_run_keeps_the_cooldown_free_so_the_next_check_retries(weather):
    started, _ = weather
    coldsnap._run_status["run"] = "locked"
    coldsnap.check(ist(6))
    coldsnap._run_status["run"] = "started"
    assert coldsnap.check(ist(9))["runs"] == 1 and len(started) == 2


def test_a_save_failure_in_one_district_still_writes_the_status(weather, monkeypatch):
    monkeypatch.setattr(coldsnap, "_save", lambda row: (_ for _ in ()).throw(RuntimeError("throttled")))
    assert coldsnap.check(ist(9))["failed"] == 1
    assert db.table("Config").get_item(Key={"pk": coldsnap.WEATHER_KEY})["Item"]["ok"] is False


@pytest.mark.parametrize(("hour", "expect"), [(0, 1.0), (3, 1.0), (6, 2.0), (21, 2.0)])
def test_the_coming_night_is_today_before_6am_and_tomorrow_after(monkeypatch, hour, expect):
    body = json.dumps({"daily": {"temperature_2m_min": [10.0] * 7 + [1.0, 2.0]}}).encode()

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, *a): return body

    monkeypatch.setattr(coldsnap.urllib.request, "urlopen", lambda url, timeout: Resp())
    assert coldsnap.forecast(coldsnap.Point(lat=17.4, lng=78.5), ist(hour)) == (expect, 10.0)
