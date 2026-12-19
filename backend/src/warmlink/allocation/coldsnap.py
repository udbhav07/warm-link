"""HLD L16, FR-7.6: the cold-snap watcher. Every 3 h it checks each district with shelters against the IMD-style
cold-wave rule, keeps the district's snap state in Config (`coldsnap#<district>`), and starts an extra
district-only Agent-1 run when the window allows. Agent-1 adds the urgency boost itself (inputs.open_lines).
"""

import json
import logging
import os
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from statistics import mean

import boto3
from boto3.dynamodb.conditions import Key

from warmlink.matching.rules import IST, quiet
from warmlink.shared import db
from warmlink.shared.config import DEFAULTS
from warmlink.shared.enums import Role, RunTrigger, UserStatus
from warmlink.shared.models import DistrictColdSnap, Point, User

log = logging.getLogger()
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_KEY = "weather#status"  # last watcher outcome; a failure shows on Admin's Flags


def is_snap(tonight_min: float, past_avg_min: float) -> bool:
    """IMD plains rule: <= 4 C, or <= 10 C and at least 4.5 C below the recent average (7-day stand-in for normal)."""
    if tonight_min <= float(DEFAULTS["cold_snap/min_temp_c"]):
        return True
    return tonight_min <= float(DEFAULTS["cold_snap/cool_temp_c"]) and past_avg_min - tonight_min >= float(DEFAULTS["cold_snap/drop_below_avg_c"])


def forecast(point: Point, at: datetime) -> tuple[float, float]:
    """(the coming night's minimum, the average minimum of the past 7 days), from Open-Meteo (no key)."""
    query = urllib.parse.urlencode({"latitude": point.lat, "longitude": point.lng, "daily": "temperature_2m_min",
                                    "past_days": 7, "forecast_days": 2, "timezone": "Asia/Kolkata"})
    with urllib.request.urlopen(f"{FORECAST_URL}?{query}", timeout=10) as r:
        mins = json.load(r)["daily"]["temperature_2m_min"]  # 7 past days, today, tomorrow
    # The night's low falls around dawn: before 06:00 it is today's minimum (mins[7]), after it tomorrow's (mins[8]).
    tonight = mins[7] if at.astimezone(IST).hour < 6 else mins[8]
    past = [m for m in mins[:7] if m is not None]
    if tonight is None or not past:
        raise ValueError("forecast has gaps")
    return float(tonight), mean(past)


def districts() -> dict[str, list[User]]:
    items = db.all_pages(db.table("Users").query, IndexName="byRoleDistrict", KeyConditionExpression=Key("role").eq(Role.SHELTER.value))
    out: dict[str, list[User]] = {}
    for u in (User.model_validate(db.from_ddb(i)) for i in items):
        if u.status == UserStatus.ACTIVE and u.district and u.place:
            out.setdefault(u.district, []).append(u)
    return out


def _load(district: str) -> DistrictColdSnap:
    item = db.table("Config").get_item(Key={"pk": f"coldsnap#{district}"}).get("Item")
    return DistrictColdSnap.model_validate(db.from_ddb(item)) if item else DistrictColdSnap(pk=f"coldsnap#{district}", active=False)


def _save(row: DistrictColdSnap) -> None:
    db.table("Config").put_item(Item=db.to_ddb(row.to_item()))


def active_districts() -> set[str]:
    """Read by Agent-1 for the boost. A missing table or row means no snap anywhere."""
    items = db.all_pages(db.table("Config").scan, FilterExpression="begins_with(pk, :p) AND active = :t",
                         ExpressionAttributeValues={":p": "coldsnap#", ":t": True})
    return {i["pk"].removeprefix("coldsnap#") for i in items}


def next_state(row: DistrictColdSnap, snap: bool, at: datetime) -> DistrictColdSnap:
    """Ends at the first check where neither condition holds, or after 48 h; a capped snap re-arms only after a
    check where neither holds."""
    if not snap:
        return row.model_copy(update={"active": False, "started_at": None, "capped": False})
    if row.capped:
        return row
    if row.active and row.started_at and at - row.started_at >= timedelta(hours=float(DEFAULTS["cold_snap/max_duration_h"])):
        return row.model_copy(update={"active": False, "started_at": None, "capped": True})
    if not row.active:
        return row.model_copy(update={"active": True, "started_at": at})
    return row


def in_window(at: datetime) -> bool:
    """Outside quiet hours, with at least 4 h before both the next scheduled run (05:00, 17:00) and 22:00."""
    if quiet(at):
        return False
    t = at.astimezone(IST)
    day = t.replace(hour=0, minute=0, second=0, microsecond=0)
    nxt = day + timedelta(hours=17) if t.hour < 17 else day + timedelta(days=1, hours=5)
    lead = timedelta(hours=float(DEFAULTS["cold_snap/lead_time_h"]))
    return nxt - t >= lead and day + timedelta(hours=22) - t >= lead


def _cooled(row: DistrictColdSnap, at: datetime) -> bool:
    return row.last_extra_run_at is None or at - row.last_extra_run_at >= timedelta(hours=float(DEFAULTS["cold_snap/cooldown_h"]))


def _start_run(shelters: list[User]) -> str:
    """The allocation start Lambda, waited on so a run refused by the lock doesn't use up the 12 h cooldown:
    "started" or "locked" (the next check retries while the window lasts)."""
    payload = {"trigger": RunTrigger.COLD_SNAP.value, "shelters": sorted(s.user_id for s in shelters)}
    r = boto3.client("lambda").invoke(FunctionName=os.environ["ALLOCATION_START_FUNCTION"], Payload=json.dumps(payload).encode())
    if r.get("FunctionError"):
        raise RuntimeError(f"allocation start failed: {r['Payload'].read()[:200]!r}")
    return json.load(r["Payload"]).get("status", "failed")


def check(at: datetime) -> dict:
    done = {"districts": 0, "active": 0, "runs": 0, "failed": 0}
    errors = []
    for district, shelters in districts().items():
        done["districts"] += 1
        try:  # one district's failure never stops the others, and the status row is always written
            point = Point(lat=mean(s.place.point.lat for s in shelters), lng=mean(s.place.point.lng for s in shelters))
            tonight, past = forecast(point, at)
            row = next_state(_load(district), is_snap(tonight, past), at)
            if row.active:
                done["active"] += 1
                if in_window(at) and _cooled(row, at) and _start_run(shelters) == "started":
                    row = row.model_copy(update={"last_extra_run_at": at})
                    done["runs"] += 1
            _save(row)
            log.info(json.dumps({"event": "cold_snap_check", "district": district, "tonight": tonight, "pastAvg": round(past, 1),
                                 "active": row.active, "capped": row.capped}))
        except Exception as e:  # e.g. the forecast is down: no snap can trigger, so Admin is flagged
            log.exception("cold-snap check for %s failed", district)
            errors.append(f"{district}: {e}"[:200])
            done["failed"] += 1
    db.table("Config").put_item(Item={"pk": WEATHER_KEY, "ok": not errors, "errors": errors, "at": at.isoformat()})
    return done


def simulate(district: str, at: datetime) -> dict:
    """FR-6.4, for the demo: the snap starts now, and an extra run starts unless it's quiet hours. The lead time and
    12 h cooldown are skipped so a demo can repeat. shortcut: the next real check ends a simulated snap if the
    weather isn't cold, so the boost lasts up to 3 h."""
    shelters = districts().get(district)
    if not shelters:
        return {"district": district, "active": False, "run": "no_shelters"}
    row = _load(district)
    row = row.model_copy(update={"active": True, "started_at": at, "capped": False})
    run = "quiet_hours" if quiet(at) else _start_run(shelters)
    if run == "started":
        row = row.model_copy(update={"last_extra_run_at": at})
    _save(row)
    return {"district": district, "active": True, "run": run}


def handler(event, _context):
    """EventBridge Scheduler, every 3 h at 00:00, 03:00 ... 21:00 IST."""
    return check(datetime.now(UTC))
