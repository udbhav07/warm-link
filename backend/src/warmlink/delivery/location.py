"""Live tracking and the 100 m check (DF-2, FR-9.2, FR-9.3, plan §2.4 Tracking).

The phone posts positions to the API, which writes them to the Location Service tracker with the volunteer's user
ID as the device ID. No AWS credentials live on the phone. The Reached check reads the last position back.
"""

import os
from datetime import datetime, timedelta

import boto3
from botocore.exceptions import ClientError

from warmlink.allocation.inputs import km
from warmlink.shared.models import Point

REACHED_M = 100  # FR-9.3
FRESH = timedelta(minutes=10)  # an older fix can't prove the volunteer is there now; I'm here is the fallback


def _geo():
    return boto3.client("location")


def record(volunteer_id: str, point: Point, accuracy_m: float, ts: datetime) -> None:
    out = _geo().batch_update_device_position(
        TrackerName=os.environ["TRACKER_NAME"],
        Updates=[{"DeviceId": volunteer_id, "SampleTime": ts, "Position": [point.lng, point.lat],
                  "Accuracy": {"Horizontal": accuracy_m}}],
    )
    if out.get("Errors"):
        raise RuntimeError(f"tracker refused the position: {out['Errors'][0].get('Error')}")


def last(volunteer_id: str) -> tuple[Point, datetime] | None:
    try:
        out = _geo().get_device_position(TrackerName=os.environ["TRACKER_NAME"], DeviceId=volunteer_id)
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException":
            return None  # never tracked
        raise
    lng, lat = out["Position"]
    return Point(lat=lat, lng=lng), out["SampleTime"]


def distance_m(volunteer_id: str, place: Point, at: datetime) -> float | None:
    """Metres from the last fresh position, or None when there is no fresh fix."""
    pos = last(volunteer_id)
    if pos is None or at - pos[1] > FRESH:
        return None
    return km(pos[0], place) * 1000
