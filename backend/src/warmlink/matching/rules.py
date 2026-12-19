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
    # FR-3.1: any stay location inside the round's band counts; the nearest of those is the stay distance.
    in_band = [d for d in (km(s.point, warehouse) for s in profile.stay_locations) if r.band_min_km <= d <= r.band_max_km]
    if not in_band:
        return None
    stay_km, trip_km = min(in_band), km(warehouse, shelter)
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
    """FR-3.8: by the run boundary the accept falls in (05:00-17:00 -> 16:30 that day; 17:00-05:00 -> the next
    04:30), but never less than 90 min after accept, so a late accept keeps a fair window."""
    local = accepted_at.astimezone(IST)
    if time(5) <= local.time() < time(17):
        run_deadline = datetime.combine(local.date(), time(16, 30), IST)
    else:
        day = local.date() + timedelta(days=1) if local.time() >= time(17) else local.date()
        run_deadline = datetime.combine(day, time(4, 30), IST)
    return max(run_deadline, local + timedelta(minutes=90))
