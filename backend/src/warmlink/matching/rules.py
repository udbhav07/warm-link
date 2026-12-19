"""The one eligibility rule (FR-3.1, FR-8.2a, FR-8.2b), shared by Agent-2, Agent-3 and Accept, plus IST clock helpers."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from warmlink.allocation.inputs import km
from warmlink.shared.config import DEFAULTS, ROUNDS, RoundRule
from warmlink.shared.models import Point, VolunteerProfile

IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class Fit:
    stay_km: float  # nearest stay location -> warehouse
    trip_km: float  # warehouse -> shelter
    overage: float  # 0 when every own limit is met; else the largest relative overrun (0.05 = 5% over)

    @property
    def needs_tolerance(self) -> bool:
        return self.overage > 0

    @property
    def order(self) -> tuple:
        """FR-8.2: those within their own limits first, nearest first; then smallest overage first."""
        return (1, self.overage, self.stay_km) if self.needs_tolerance else (0, self.stay_km)


def rule(round_: int) -> RoundRule:
    return ROUNDS[round_ - 1]


def fit(profile: VolunteerProfile, weight_kg: float, warehouse: Point, shelter: Point, round_: int, trips_today: int) -> Fit | None:
    """None if this volunteer can't be offered (or accept) this order in this round. Callers check Available and
    account status; this checks the band, the limits with the round's tolerance, and trips left today."""
    r = rule(round_)
    stay_km = min(km(s.point, warehouse) for s in profile.stay_locations)
    trip_km = km(warehouse, shelter)
    if not (r.band_min_km <= stay_km <= r.band_max_km):
        return None
    if trips_today >= profile.trips_per_day + r.extra_trips:
        return None
    ratios = (
        (weight_kg / profile.carry_capacity_kg, r.weight_tolerance),
        (stay_km / profile.max_stay_to_warehouse_km, r.distance_tolerance),
        (trip_km / profile.max_trip_km, r.distance_tolerance),
    )
    if any(ratio > 1 + tol + 1e-9 for ratio, tol in ratios):
        return None
    return Fit(stay_km, trip_km, max(0.0, *(ratio - 1 for ratio, _ in ratios)))


# ---------------------------------------------------------------- clock (all rules are in IST)


def ist_date(at: datetime) -> str:
    return at.astimezone(IST).date().isoformat()


def quiet(at: datetime) -> bool:
    """FR-8.6: no pings between 22:00 and 06:00 IST."""
    start, end = (time.fromisoformat(t) for t in DEFAULTS["matching/quiet_hours"])
    now = at.astimezone(IST).time()
    return now >= start or now < end


def pickup_deadline(accepted_at: datetime) -> datetime:
    """FR-3.8: 30 min before the next scheduled run (04:30 or 16:30 IST), but never less than 90 min after accept."""
    local = accepted_at.astimezone(IST)
    candidates = [datetime.combine(local.date() + timedelta(days=d), time(h, 30), IST) for d in (0, 1) for h in (4, 16)]
    run_deadline = min(c for c in candidates if c > local)
    return max(run_deadline, local + timedelta(minutes=90))
