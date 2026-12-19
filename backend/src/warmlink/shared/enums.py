"""Fixed vocabularies shared by every Lambda, the agents and the app (REQUIREMENTS FR-2, FR-4, FR-5, plan §2.4)."""

from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    VOLUNTEER = "volunteer"
    WAREHOUSE = "warehouse"
    SHELTER = "shelter"


class UserStatus(StrEnum):
    ACTIVE = "active"
    DEACTIVATED = "deactivated"


class Category(StrEnum):
    BEDSHEETS = "bedsheets"
    BLANKETS = "blankets"
    SHIRTS = "shirts"
    PANTS = "pants"
    SWEATERS = "sweaters"
    OTHERS = "others"


_CLOTHING_SIZES = frozenset(
    {"kids_s", "kids_m", "kids_l", "adult_s", "adult_m", "adult_l", "adult_xl", "adult_xxl"}
)
_BEDDING_SIZES = frozenset({"single", "double"})

# FR-4.2. Others has free-text sizes (<= 20 chars), so it has no fixed list.
SIZES_BY_CATEGORY: dict[Category, frozenset[str] | None] = {
    Category.SHIRTS: _CLOTHING_SIZES,
    Category.PANTS: _CLOTHING_SIZES,
    Category.SWEATERS: _CLOTHING_SIZES,
    Category.BEDSHEETS: _BEDDING_SIZES,
    Category.BLANKETS: _BEDDING_SIZES,
    Category.OTHERS: None,
}


class RequestStatus(StrEnum):
    OPEN = "open"
    PARTLY_FULFILLED = "partly_fulfilled"
    FULFILLED = "fulfilled"
    CANCELLED = "cancelled"


class OrderStatus(StrEnum):
    AWAITING_VOLUNTEER = "awaiting_volunteer"
    CONFIRMED = "confirmed"
    TRIP_STARTED = "trip_started"
    AT_WAREHOUSE = "at_warehouse"
    WH_VOLUNTEER_REACHED = "wh_volunteer_reached"
    GOODS_GIVEN = "goods_given"
    GOODS_RECEIVED = "goods_received"
    AT_SHELTER = "at_shelter"
    SHELTER_VOLUNTEER_REACHED = "shelter_volunteer_reached"
    AWAITING_OTP = "awaiting_otp"
    COMPLETED = "completed"
    # side exits
    UNASSIGNED = "unassigned"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    UNRESOLVED = "unresolved"
    RETURNED = "returned"
    LOST = "lost"
    OTP_FLAGGED = "otp_flagged"


class PingResponse(StrEnum):
    NONE = "none"
    ACCEPTED = "accepted"
    DISMISSED = "dismissed"


class AcceptStatus(StrEnum):
    """Read by GET /pings/{orderId}/status while the app shows "Waiting for confirmation" (FR-3.4)."""

    PENDING = "pending"
    WON = "won"
    LOST = "lost"


class RunTrigger(StrEnum):
    SCHEDULED = "scheduled"
    COLD_SNAP = "cold_snap"
    MANUAL = "manual"


class RunStatus(StrEnum):
    RUNNING = "running"
    COMMITTING = "committing"
    COMMITTED = "committed"
    PARTIAL = "partial"
    AI_FALLBACK = "ai_fallback"
    FAILED = "failed"


class Actor(StrEnum):
    """Who may perform a status transition."""

    SYSTEM = "system"  # agents, sweepers, accept processor
    VOLUNTEER = "volunteer"
    WAREHOUSE = "warehouse"
    SHELTER = "shelter"
    ADMIN = "admin"
