"""One-off round timers (plan §2.2): an EventBridge Scheduler schedule per round entry that calls Agent-3 when the
ping window closes, then deletes itself. A missed timer is caught by Agent-3's 30-minute sweep.
"""

import json
import os
import re
import secrets
from datetime import UTC, datetime, timedelta

import boto3

from warmlink.shared.config import DEFAULTS

SOON = timedelta(minutes=1)  # Scheduler needs a future time; an empty round moves on a minute later


def round_timer(order_id: str, round_: int, fire_at: datetime, *, started_at: datetime | None, action: str = "close") -> None:
    """action "close": close the round entered at started_at; "reenter": a volunteer cancelled, re-ping this round."""
    safe = re.sub(r"[^0-9A-Za-z_.-]", "-", order_id)
    name = f"{os.environ['TIMER_PREFIX']}{safe}-r{round_}-{secrets.token_hex(3)}"[:64]
    payload = {"action": action, "orderId": order_id, "round": round_,
               "startedAt": started_at.isoformat() if started_at else None}
    boto3.client("scheduler").create_schedule(
        Name=name,
        ScheduleExpression=f"at({fire_at.astimezone(UTC):%Y-%m-%dT%H:%M:%S})",
        ScheduleExpressionTimezone="UTC",
        FlexibleTimeWindow={"Mode": "OFF"},
        ActionAfterCompletion="DELETE",
        Target={"Arn": os.environ["AGENT3_ARN"], "RoleArn": os.environ["SCHEDULER_ROLE_ARN"], "Input": json.dumps(payload)},
    )


def window() -> timedelta:
    return timedelta(minutes=int(DEFAULTS["matching/ping_window_min"]))


def after_pings(order_id: str, round_: int, started_at: datetime, sent: int) -> None:
    """The round's close timer: at the end of the ping window, or almost at once if nobody was eligible (FR-8.3)."""
    round_timer(order_id, round_, started_at + (window() if sent else SOON), started_at=started_at)

