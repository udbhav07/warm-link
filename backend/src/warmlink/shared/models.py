"""DynamoDB row shapes (plan §3). Attribute names are camelCase in DynamoDB and JSON; Python uses snake_case.

These models are the contract between the API Lambdas, Agent-1 (which writes Orders) and Agent-2/3 and the
accept processor (which read them). Change a field here and every reader sees it.
"""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from warmlink.shared.enums import (
    AcceptStatus,
    Category,
    OrderStatus,
    PingResponse,
    RequestStatus,
    Role,
    RunStatus,
    RunTrigger,
    SIZES_BY_CATEGORY,
    UserStatus,
)
from warmlink.shared.ids import BUNDLE_ID_PATTERN


class Contract(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        extra="forbid",
    )

    def to_item(self) -> dict:
        """Shape for DynamoDB and JSON: camelCase, no None values."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


# Indian mobile numbers in E.164 (FR-2.5).
Phone = Annotated[str, Field(pattern=r"^\+91[6-9]\d{9}$")]
BundleId = Annotated[str, Field(pattern=BUNDLE_ID_PATTERN)]
Urgency = Annotated[int, Field(ge=1, le=5)]
Qty = Annotated[int, Field(ge=1)]


class Point(Contract):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class StayLocation(Contract):
    label: str = Field(min_length=1, max_length=30)
    point: Point


class VolunteerProfile(Contract):
    """FR-3.1 signup fields beyond name, phone, email."""

    stay_locations: list[StayLocation] = Field(min_length=1, max_length=3)
    carry_capacity_kg: float = Field(gt=0, le=100)
    max_trip_km: float = Field(gt=0)  # warehouse -> shelter
    max_stay_to_warehouse_km: float = Field(gt=0)
    trips_per_day: int = Field(ge=1)
    available: bool = True  # FR-3.0, on after signup


class PlaceProfile(Contract):
    """Warehouse (§4.1) and Shelter (§5.1) fields entered by an Admin."""

    org_name: str = Field(min_length=1, max_length=100)
    address: str = Field(min_length=1, max_length=300)
    point: Point
    people_housed: int | None = Field(default=None, ge=0)  # shelters only


class SizeChoice(Contract):
    """Category + size, shared by bundles, request lines and order lines (FR-4.1, FR-4.2, FR-5.1)."""

    category: Category
    size: str = Field(min_length=1, max_length=20)
    other_description: str | None = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def _size_fits_category(self) -> Self:
        allowed = SIZES_BY_CATEGORY[self.category]
        if allowed is not None and self.size not in allowed:
            raise ValueError(f"size {self.size!r} is not valid for {self.category}")
        if (self.category == Category.OTHERS) != (self.other_description is not None):
            raise ValueError("other_description is required for Others and only for Others")
        return self


# ---------------------------------------------------------------- Users


class User(Contract):
    user_id: str
    role: Role
    status: UserStatus = UserStatus.ACTIVE
    name: str = Field(min_length=1, max_length=100)
    phone: Phone
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    state: str | None = None  # warehouse and shelter; GSI role+district
    district: str | None = None
    volunteer: VolunteerProfile | None = None
    place: PlaceProfile | None = None
    device_endpoint_arns: list[str] = []
    created_at: datetime

    @model_validator(mode="after")
    def _profile_matches_role(self) -> Self:
        # A volunteer row exists from email confirmation; the profile follows with PATCH /me (CONTRACTS.md choice 1).
        if self.volunteer is not None and self.role != Role.VOLUNTEER:
            raise ValueError("volunteer profile is only for volunteers")
        is_place = self.role in (Role.WAREHOUSE, Role.SHELTER)
        if is_place != (self.place is not None):
            raise ValueError("place profile is required for warehouses and shelters and only for them")
        if is_place and not (self.state and self.district):
            raise ValueError("warehouses and shelters need state and district")
        return self

    @property
    def profile_complete(self) -> bool:
        """Agents and pings skip volunteers who have not saved their §3.1 fields yet."""
        return self.role != Role.VOLUNTEER or self.volunteer is not None


# ---------------------------------------------------------------- Bundles


class Bundle(SizeChoice):
    warehouse_id: str
    bundle_id: BundleId
    type: str | None = Field(default=None, max_length=30)
    count: Qty
    available_count: int = Field(ge=0)
    reserved_count: int = Field(default=0, ge=0)
    handed_over_count: int = Field(default=0, ge=0)
    unresolved_count: int = Field(default=0, ge=0)
    delivered_count: int = Field(default=0, ge=0)
    lost_count: int = Field(default=0, ge=0)
    piece_weight_kg: float = Field(gt=0)
    weight_flagged: bool = False  # Bedrock estimate failed, mid-range used (FR-4.1)
    handled_flags: list[str] = []  # Admin flag kinds marked handled on this row
    created_at: datetime

    @model_validator(mode="after")
    def _states_add_up(self) -> Self:
        total = (
            self.available_count
            + self.reserved_count
            + self.handed_over_count
            + self.unresolved_count
            + self.delivered_count
            + self.lost_count
        )
        if total != self.count:
            raise ValueError(f"state counts add to {total}, not count {self.count} (FR-4.5)")
        return self

    @property
    def editable(self) -> bool:
        """FR-4.6: edit or delete only when every piece is Available."""
        return self.available_count == self.count


# ---------------------------------------------------------------- Requests


class TypePreference(Contract):
    """'if possible, 5 of the 10 shirts as T-shirts' (FR-4.7a, FR-5.2)."""

    type: str = Field(min_length=1, max_length=30)
    qty: Qty


class RequestLine(SizeChoice):
    line_no: int = Field(ge=1)
    qty: Qty
    open_qty: int = Field(ge=0)
    urgency: Urgency = 3  # read from instructions at submit (FR-5.2a); 3 if Bedrock fails
    type_preference: TypePreference | None = None

    @model_validator(mode="after")
    def _open_within_qty(self) -> Self:
        if self.open_qty > self.qty:
            raise ValueError("open_qty cannot exceed qty")
        if self.type_preference and self.type_preference.qty > self.qty:
            raise ValueError("type preference qty cannot exceed line qty")
        return self


class Request(Contract):
    shelter_id: str
    request_id: str
    instructions: str = Field(min_length=1, max_length=500)
    lines: list[RequestLine] = Field(min_length=1)
    status: RequestStatus = RequestStatus.OPEN
    read_flagged: bool = False  # Bedrock read failed, defaults used (FR-5.2a)
    handled_flags: list[str] = []
    # Bumped by every write (shelter edits, Agent-1 allocation); each writer conditions on the version it read.
    version: int = Field(default=0, ge=0)
    created_at: datetime

    @model_validator(mode="after")
    def _line_numbers_unique(self) -> Self:
        nos = [line.line_no for line in self.lines]
        if len(nos) != len(set(nos)):
            raise ValueError("line_no must be unique within a request")
        return self

    @property
    def allocated(self) -> bool:
        """Some quantity is already in an order (FR-5.4)."""
        return any(line.open_qty < line.qty for line in self.lines)


# ---------------------------------------------------------------- Orders (Agent-1 -> Agent-2/3 handoff)


class OrderLine(Contract):
    bundle_id: BundleId
    request_id: str
    line_no: int = Field(ge=1)
    qty: Qty
    piece_weight_kg: float = Field(gt=0)


class Order(Contract):
    order_id: str  # runId#n
    run_id: str
    warehouse_id: str
    shelter_id: str
    lines: list[OrderLine] = Field(min_length=1)
    weight_kg: float = Field(gt=0)
    type_preferences: list[TypePreference] = []
    reason: str = Field(min_length=1, max_length=500)  # FR-7.4
    status: OrderStatus = OrderStatus.AWAITING_VOLUNTEER
    round: int | None = Field(default=1, ge=1, le=4)
    round_started_at: datetime | None = None  # set once when the round's pings go out (Agent-2/3 claim it)
    volunteer_id: str | None = None
    trip_id: str | None = None  # set by Start trip; orders grouped into one trip share it (FR-3.4b)
    accepted_at: datetime | None = None
    deadline: datetime | None = None  # FR-3.8, set on accept
    completed_at: datetime | None = None  # correct OTP (DF-11); history is sorted by it
    unassigned_reason: str | None = None  # after_round_4 or quiet_hours (FR-8.5, FR-8.6)
    otp_hash: str | None = None  # only a hash, never the code (FR-5.7)
    otp_expires_at: datetime | None = None
    otp_attempts: int = Field(default=0, ge=0)
    gps_unverified_warehouse: bool = False
    gps_unverified_shelter: bool = False
    problem: str | None = None  # the shelter's report on a completed delivery (FR-5.8)
    problem_at: datetime | None = None
    handled_flags: list[str] = []
    created_at: datetime

    @model_validator(mode="after")
    def _weight_matches_lines(self) -> Self:
        expected = sum(line.qty * line.piece_weight_kg for line in self.lines)
        if abs(expected - self.weight_kg) > 0.01:
            raise ValueError(f"weight_kg {self.weight_kg} != sum of lines {expected:.2f}")
        return self


# ---------------------------------------------------------------- Pings


class Ping(Contract):
    order_id: str
    volunteer_id: str
    ping_id: str
    round: int = Field(ge=1, le=4)  # Accept checks its limits against this round (FR-8.2a, FR-8.2b)
    sent_at: datetime
    response: PingResponse = PingResponse.NONE
    accept_status: AcceptStatus | None = None
    expires_at_epoch: int  # DynamoDB TTL, cleanup only; expiry is checked from sent_at


# ---------------------------------------------------------------- Agent runs


class AgentRun(Contract):
    run_id: str
    instance: str  # "run" for the run row, "instance#N" per Agent-1 instance
    trigger: RunTrigger
    status: RunStatus = RunStatus.RUNNING
    started_at: datetime
    shelter_ids: list[str] = []
    warehouse_ids: list[str] = []
    planned_order_ids: list[str] = []
    cut_pairs: list[tuple[str, str]] = []  # (warehouseId, shelterId) cut by an island split
    error: str | None = None
    # Run row: how many instances were started and how many are still running (the last one finishes the run).
    instances: int = Field(default=0, ge=0)
    running: int = Field(default=0, ge=0)
    left_out: list[str] = []  # shelters with open lines but no usable pair this run
    # Instance row: the validated plan, saved before any order is written, so a retry resumes it (plan §2.1a step 8).
    plan: list[dict] = []
    skipped_order_ids: list[str] = []  # stock or open quantities changed before save (FR-7.3c)
    finished_at: datetime | None = None


# ---------------------------------------------------------------- Small tables


class TripCounter(Contract):
    volunteer_id: str
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")  # IST date
    confirmed_trips: int = Field(ge=0)
    expires_at_epoch: int


class Notification(Contract):
    user_id: str
    ts: datetime
    type: str
    text: str = Field(max_length=500)
    read: bool = False
    order_id: str | None = None
    expires_at_epoch: int


class AuditEntry(Contract):
    entity_id: str
    ts: datetime
    actor_id: str
    action: str
    from_status: str | None = None
    to_status: str | None = None
    gps_unverified: bool = False
    note: str | None = None


class RunLock(Contract):
    pk: Literal["agent1#lock"] = "agent1#lock"
    run_id: str
    expires_at: datetime


class DistrictColdSnap(Contract):
    pk: str  # coldsnap#<district>
    active: bool
    started_at: datetime | None = None
    last_extra_run_at: datetime | None = None
    capped: bool = False  # ended by the 48 h cap; re-arms only after a check where neither condition holds
