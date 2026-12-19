"""Tunable values (plan §2.5). Defaults live here and are written to SSM Parameter Store by the CDK app under
/warmlink/<env>/<key>. Lambdas read SSM at cold start and cache it for 5 minutes, so a change needs no redeploy.
"""

from dataclasses import dataclass


# FR-2.3: this verified email becomes Admin on signup and can never be deactivated or lose the role.
ROOT_ADMIN_EMAIL = "udbhavsai.k@gmail.com"


@dataclass(frozen=True)
class RoundRule:
    """One matching round (REQUIREMENTS §8.1, FR-8.2a, FR-8.2b). Bands are stay location -> warehouse, in km."""

    number: int
    band_min_km: float
    band_max_km: float
    weight_tolerance: float
    distance_tolerance: float
    extra_trips: int


ROUNDS: tuple[RoundRule, ...] = (
    RoundRule(1, 0.0, 5.0, 0.03, 0.10, 0),
    RoundRule(2, 4.0, 8.0, 0.10, 0.10, 0),
    RoundRule(3, 7.0, 12.0, 0.15, 0.15, 0),
    RoundRule(4, 11.0, 15.0, 0.20, 0.15, 1),
)

# Piece-weight clamp per category, kg (FR-4.1). The blanket range is from the spec; the others are starting values.
PIECE_WEIGHT_RANGE_KG: dict[str, tuple[float, float]] = {
    "bedsheets": (0.3, 1.2),
    "blankets": (0.8, 3.0),
    "shirts": (0.15, 0.5),
    "pants": (0.3, 0.9),
    "sweaters": (0.3, 1.0),
    "others": (0.1, 5.0),
}



def mid_piece_weight_kg(category: str) -> float:
    """Stand-in weight until the estimator answers, and its fallback when Bedrock fails (FR-4.1)."""
    low, high = PIECE_WEIGHT_RANGE_KG[category]
    return round((low + high) / 2, 2)


# key -> default. Keys are SSM parameter names relative to /warmlink/<env>/.
DEFAULTS: dict[str, object] = {
    "bedrock/region": "ap-south-1",
    "bedrock/agent1_model": "global.anthropic.claude-sonnet-5-5",
    "bedrock/helper_model": "global.anthropic.claude-haiku-5-5",
    # Agent-1 (FR-7.3)
    "allocation/priority_weights": [3, 1, 2],  # urgency, days waiting, (1 - fill ratio)
    "allocation/days_waiting_cap": 7,
    "allocation/cost_factor": 3,  # distance x (1 + factor / volunteers_for_pair)
    "allocation/island_max_shelters": 40,
    "allocation/pick_retries": 3,
    "allocation/supply_radius_km": 15,
    # matching (FR-3.3, FR-8)
    "matching/ping_window_min": 15,
    "matching/pings_per_round": 10,
    "matching/quiet_hours": ["22:00", "06:00"],  # IST
    "matching/accept_status_poll_s": 2,
    # delivery (FR-3.4b, FR-3.8, FR-9.3, FR-5.7)
    "delivery/group_radius_km": 2,
    "delivery/reached_radius_m": 100,
    "delivery/deadline_min_after_accept": 90,
    "delivery/mid_handover_grace_min": 30,
    "delivery/otp_valid_min": 30,
    "delivery/otp_max_attempts": 5,
    "delivery/location_interval_s": 30,
    # cold snap (FR-7.6)
    "cold_snap/min_temp_c": 4.0,
    "cold_snap/cool_temp_c": 10.0,
    "cold_snap/drop_below_avg_c": 4.5,
    "cold_snap/urgency_boost": 2,
    "cold_snap/cooldown_h": 12,
    "cold_snap/max_duration_h": 48,
    "cold_snap/lead_time_h": 4,
}


def param_path(env: str, key: str) -> str:
    return f"/warmlink/{env}/{key}"
