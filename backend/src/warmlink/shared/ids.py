"""ID formats (FR-4.3, plan §2.1a step 8)."""

import re
import secrets
from datetime import datetime

# 6 chars, no confusable characters (0/O, 1/I/L), so IDs are easy to chalk on goods and read back.
BUNDLE_ID_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
BUNDLE_ID_PATTERN = rf"^[{BUNDLE_ID_ALPHABET}]{{6}}$"


def new_bundle_id() -> str:
    """Random candidate. Uniqueness is enforced by a conditional put on the bundleId GSI owner row."""
    return "".join(secrets.choice(BUNDLE_ID_ALPHABET) for _ in range(6))


def order_id(run_id: str, n: int) -> str:
    """Fixed per run, so a retried commit skips orders already written (plan §2.1a step 8)."""
    return f"{run_id}#{n}"


def ping_id(order_id_: str, volunteer_id: str, round_: int) -> str:
    """Also the SQS FIFO deduplication id for the accept (plan §2.4)."""
    return f"{order_id_}#{volunteer_id}#r{round_}"


def is_bundle_id(value: str) -> bool:
    return re.fullmatch(BUNDLE_ID_PATTERN, value) is not None


def new_request_id(now: datetime) -> str:
    """Sorts by creation time, so a shelter's requests list newest first with one query."""
    return now.strftime("R%Y%m%d%H%M%S") + "".join(secrets.choice(BUNDLE_ID_ALPHABET) for _ in range(4))


def new_run_id(now: datetime) -> str:
    """Sortable by start time; the random tail keeps two runs started in the same second apart."""
    return now.strftime("A%Y%m%d%H%M%S") + "".join(secrets.choice(BUNDLE_ID_ALPHABET) for _ in range(3))
