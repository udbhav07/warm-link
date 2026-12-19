"""Request and response bodies for the HTTP API (HLD §5). The app and the Lambdas both build against these.

Rules every endpoint follows:
- Bodies are validated here at the trust boundary (unknown fields are refused).
- Volunteer-facing views list their fields explicitly and never carry OTP data (FR-5.7).
- Exact addresses and phone numbers appear only after the volunteer is confirmed (FR-3.6).
- Every failure returns ErrorResponse; login failures all use the same code (FR-2.4).
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field

from warmlink.shared.enums import AcceptStatus, OrderStatus, Role, UserStatus
from warmlink.shared.models import (
    Bundle,
    BundleId,
    Contract,
    Phone,
    PlaceProfile,
    Point,
    Qty,
    Request,
    RequestLine,
    SizeChoice,
    TypePreference,
    Urgency,
    VolunteerProfile,
)


class ErrorResponse(Contract):
    code: str  # e.g. "invalid_login", "order_taken", "ping_expired", "not_allowed", "conflict"
    message: str


# ---------------------------------------------------------------- auth (L3)


class LoginRequest(Contract):
    identifier: str = Field(min_length=3, max_length=254)  # email or +91 phone
    password: str = Field(min_length=8, max_length=256)


class AuthTokens(Contract):
    kind: Literal["tokens"] = "tokens"
    id_token: str
    access_token: str
    refresh_token: str
    expires_in: int


class NewPasswordChallenge(Contract):
    """First login of an Admin-created account (FR-2.4a)."""

    kind: Literal["new_password_required"] = "new_password_required"
    session: str


LoginResponse = Annotated[AuthTokens | NewPasswordChallenge, Field(discriminator="kind")]


class NewPasswordRequest(Contract):
    identifier: str = Field(min_length=3, max_length=254)
    session: str
    new_password: str = Field(min_length=8, max_length=256)


# ---------------------------------------------------------------- profile (L4)


class MeView(Contract):
    user_id: str
    role: Role
    name: str
    phone: Phone
    email: str
    volunteer: VolunteerProfile | None = None
    place: PlaceProfile | None = None


class AvailabilityRequest(Contract):
    """PATCH /me/availability (FR-3.0): while off, the volunteer is left out of every agent and can't accept."""

    available: bool


class PatchMeRequest(Contract):
    """Also how a new volunteer's profile is saved right after signup confirmation (see CONTRACTS.md)."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    phone: Phone | None = None
    volunteer: VolunteerProfile | None = None
    place: PlaceProfile | None = None


class DeviceRequest(Contract):
    token: str = Field(min_length=10, max_length=4096)
    platform: Literal["android", "ios"]


class NotificationView(Contract):
    ts: datetime
    type: str
    text: str
    read: bool
    order_id: str | None = None


# ---------------------------------------------------------------- volunteer (L5)


class PingView(Contract):
    """FR-3.2: areas only, no addresses."""

    order_id: str
    ping_id: str
    round: int
    warehouse_area: str
    shelter_area: str
    stay_to_warehouse_km: float
    trip_km: float
    weight_kg: float
    piece_count: int
    expires_at: datetime


class AcceptRequest(Contract):
    ping_id: str


class AcceptStatusView(Contract):
    status: AcceptStatus


class Party(Contract):
    """The other side of a confirmed delivery (FR-3.6)."""

    name: str
    address: str
    point: Point
    phone: Phone


class BundleQty(Contract):
    bundle_id: BundleId
    qty: int


class VolunteerOrderView(Contract):
    """An explicit field list: never the stored row, so OTP fields can't leak to the volunteer (FR-5.7)."""

    order_id: str
    status: OrderStatus
    weight_kg: float
    piece_count: int
    bundles: list[BundleQty]
    warehouse_area: str
    shelter_area: str
    trip_id: str | None = None
    deadline: datetime | None = None
    code_tries_left: int | None = None
    warehouse: Party | None = None  # set only once confirmed
    shelter: Party | None = None


class VolunteerOrderList(Contract):
    orders: list[VolunteerOrderView]


class Contact(Contract):
    name: str
    phone: Phone


class PlaceOrderView(Contract):
    """What a warehouse or shelter sees of one of its own deliveries (FR-4.9, FR-5.5)."""

    order_id: str
    status: OrderStatus
    weight_kg: float
    bundles: list[BundleQty]
    type_preferences: list[TypePreference] = []
    deadline: datetime | None = None
    volunteer: Contact | None = None  # once confirmed
    warehouse: Party | None = None  # for the shelter
    shelter: Party | None = None  # for the warehouse
    gps_unverified: bool = False  # the volunteer used I'm here at this place (DF-3, DF-7)
    problem: str | None = None  # FR-5.8, once reported
    created_at: datetime


class PlaceOrderList(Contract):
    orders: list[PlaceOrderView]


class PositionView(Contract):
    point: Point
    ts: datetime


class StartTripRequest(Contract):
    order_ids: list[str] = Field(min_length=1, max_length=10)


class LocationUpdate(Contract):
    point: Point
    accuracy_m: float = Field(ge=0)
    ts: datetime


class ReachedRequest(Contract):
    im_here: bool = False  # GPS fallback (DF-3, DF-7): marks the step gpsUnverified
    point: Point | None = None  # the fix at the tap; else the tracker's last stored one (FR-9.3)
    accuracy_m: float = Field(default=50, ge=0)


class OtpSubmit(Contract):
    code: str = Field(pattern=r"^\d{6}$")


class ProblemRequest(Contract):
    """FR-5.8: what was missing or wrong."""

    text: str = Field(min_length=1, max_length=500, pattern=r"\S")  # not only spaces: one report per delivery


class CancelRequest(Contract):
    reason: str = Field(min_length=1, max_length=300)


# ---------------------------------------------------------------- warehouse (L6)


class CreateBundleRequest(SizeChoice):
    type: str | None = Field(default=None, max_length=30)
    count: Qty


class PatchBundleRequest(SizeChoice):
    type: str | None = Field(default=None, max_length=30)
    count: Qty


class BundleList(Contract):
    bundles: list[Bundle]


class SwapRequest(Contract):
    from_bundle_id: BundleId
    to_bundle_id: BundleId


# ---------------------------------------------------------------- shelter (L7)


class RequestLineInput(SizeChoice):
    qty: Qty


class CreateRequestRequest(Contract):
    instructions: str = Field(min_length=1, max_length=500)
    lines: list[RequestLineInput] = Field(min_length=1, max_length=30)


class ReadBackCorrection(Contract):
    """The shelter corrects 'We read this as: ...' (FR-5.2a)."""

    line_no: int = Field(ge=1)
    urgency: Urgency
    type_preference: TypePreference | None = None


class PatchRequestRequest(Contract):
    instructions: str | None = Field(default=None, min_length=1, max_length=500)
    lines: list[RequestLineInput] | None = None  # replaces lines not yet in an order
    corrections: list[ReadBackCorrection] = []


class RequestList(Contract):
    requests: list[Request]


class OtpView(Contract):
    code: str
    expires_at: datetime


class ProblemReport(Contract):
    text: str = Field(min_length=1, max_length=500)


# ---------------------------------------------------------------- admin (L4, L8)


class CreateAccountRequest(Contract):
    role: Literal[Role.WAREHOUSE, Role.SHELTER, Role.ADMIN]
    name: str = Field(min_length=1, max_length=100)  # manager or contact person for places
    phone: Phone
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    state: str | None = None
    district: str | None = None
    place: PlaceProfile | None = None


class AdminUserView(MeView):
    status: UserStatus
    state: str | None = None
    district: str | None = None


class AdminUserList(Contract):
    users: list[AdminUserView]


class RunAgentRequest(Contract):
    agent: Literal["agent1", "agent2", "agent3", "cold_snap"]


class ColdSnapRequest(Contract):
    district: str = Field(min_length=1, max_length=100)


# ---------------------------------------------------------------- admin views (FR-6.2, FR-6.3, FR-6.5)


class AdminOrderView(Contract):
    """Every order, with place and volunteer names resolved; never the OTP hash."""

    order_id: str
    run_id: str
    status: OrderStatus
    warehouse: str
    shelter: str
    volunteer: str | None = None
    weight_kg: float
    bundles: list[BundleQty]
    reason: str
    round: int | None = None
    deadline: datetime | None = None
    unassigned_reason: str | None = None
    gps_unverified: bool = False
    otp_attempts: int = 0
    problem: str | None = None
    created_at: datetime


class AdminOrderList(Contract):
    orders: list[AdminOrderView]


class AdminRequestView(Contract):
    shelter: str
    request_id: str
    status: str
    instructions: str | None = None
    lines: list[RequestLine]
    read_flagged: bool = False
    created_at: datetime


class AdminRequestList(Contract):
    requests: list[AdminRequestView]


class AdminRunView(Contract):
    run_id: str
    trigger: str
    status: str
    started_at: datetime
    finished_at: datetime | None = None
    error: str | None = None
    instances: int = 0
    left_out: list[str] = []  # shelter names with open lines but no usable pair
    order_count: int = 0


class AdminRunList(Contract):
    runs: list[AdminRunView]


class AdminRunDetail(AdminRunView):
    orders: list[AdminOrderView]  # each with its reason (FR-7.4)


class AdminFlag(Contract):
    kind: Literal["weather_down", "cold_snap", "problem_report", "otp_lockout", "no_show", "unassigned", "unresolved", "gps_unverified", "weight_estimate", "urgency_read"]
    entity_id: str  # order, bundle or request ID
    place: str
    note: str
    can_handle: bool = False  # the rest clear themselves, or by an action (cancel, Goods returned)


class FlagHandledRequest(Contract):
    kind: Literal["problem_report", "no_show", "unassigned", "gps_unverified", "weight_estimate", "urgency_read"]
    entity_id: str = Field(min_length=1, max_length=200)


class AdminFlagList(Contract):
    flags: list[AdminFlag]
