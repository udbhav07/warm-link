import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from warmlink.shared import api
from warmlink.shared.config import ROUNDS
from warmlink.shared.enums import Actor, OrderStatus as S
from warmlink.shared.ids import BUNDLE_ID_ALPHABET, is_bundle_id, new_bundle_id
from warmlink.shared.models import Bundle, Order, Request, SizeChoice, User
from warmlink.shared.transitions import TERMINAL, TRANSITIONS, can_transition

FIXTURE = Path(__file__).parent / "fixtures" / "assignment"
NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def seed():
    return json.loads((FIXTURE / "seed.json").read_text())


@pytest.fixture(scope="module")
def expected():
    return json.loads((FIXTURE / "expected.json").read_text())


# ---------------------------------------------------------------- fixture


def test_seed_matches_contracts(seed):
    users = [User.model_validate(u) for k in ("warehouses", "shelters", "volunteers") for u in seed[k]]
    assert Counter(u.role for u in users) == {"volunteer": 25, "shelter": 6, "warehouse": 3}
    assert len({u.phone for u in users}) == len(users) and len({u.email for u in users}) == len(users)
    [Bundle.model_validate(b) for b in seed["bundles"]]
    [Request.model_validate(r) for r in seed["requests"]]


def test_expected_never_overallocates(seed, expected):
    """FR-7.3b on the fixture itself: stock per merged row and open qty per line are never exceeded."""
    stock = Counter()
    for b in seed["bundles"]:
        stock[(b["warehouseId"], b["category"], b["size"], b.get("type"))] += b["availableCount"]
    taken = Counter()
    per_line = Counter()
    for r in expected["rank"]:
        taken[(r["warehouseId"], r["category"], r["size"], r["type"])] += r["qty"]
        per_line[(r["requestId"], r["lineNo"])] += r["qty"]
    assert all(taken[k] <= stock[k] for k in taken)
    open_qty = {(r["requestId"], l["lineNo"]): l["openQty"] for r in seed["requests"] for l in r["lines"]}
    assert all(per_line[k] <= open_qty[k] for k in per_line)
    for key, left in expected["stillOpen"].items():
        rid, no = key.split("#")
        assert per_line[(rid, int(no))] + left == open_qty[(rid, int(no))]
    boxed = Counter()
    for box in expected["boxes"]:
        for line in box["lines"]:
            boxed[(box["warehouseId"], box["shelterId"], line["requestId"], line["lineNo"])] += line["qty"]
    ranked = Counter()
    for r in expected["rank"]:
        ranked[(r["warehouseId"], r["shelterId"], r["requestId"], r["lineNo"])] += r["qty"]
    assert boxed == ranked  # nothing was left unpacked in this fixture
    assert expected["leftOut"] == ["S6"]


# ---------------------------------------------------------------- models


def _bundle(**over):
    data = dict(
        warehouse_id="W1", bundle_id="A2B3C4", category="blankets", size="single", count=5,
        available_count=5, piece_weight_kg=1.8, created_at=NOW,
    )
    return Bundle(**(data | over))


def test_bundle_state_counts_must_add_up():
    assert _bundle(available_count=3, reserved_count=2).editable is False
    with pytest.raises(ValidationError, match="FR-4.5"):
        _bundle(available_count=3)


@pytest.mark.parametrize(
    "category,size,other,ok",
    [
        ("shirts", "adult_m", None, True),
        ("blankets", "adult_m", None, False),
        ("blankets", "double", None, True),
        ("others", "free", "Woollen caps", True),
        ("others", "free", None, False),
        ("shirts", "adult_m", "not allowed", False),
    ],
)
def test_size_must_fit_category(category, size, other, ok):
    make = lambda: SizeChoice(category=category, size=size, other_description=other)  # noqa: E731
    if ok:
        make()
    else:
        with pytest.raises(ValidationError):
            make()


def test_profile_must_match_role(seed):
    shelter = dict(seed["shelters"][0])
    with pytest.raises(ValidationError):
        User.model_validate(shelter | {"role": "volunteer"})
    with pytest.raises(ValidationError):
        User.model_validate(shelter | {"district": None})


def test_order_weight_must_match_lines():
    line = dict(bundle_id="A2B3C4", request_id="R1", line_no=1, qty=2, piece_weight_kg=1.5)
    base = dict(order_id="run1#1", run_id="run1", warehouse_id="W1", shelter_id="S1", lines=[line], reason="r", created_at=NOW)
    Order(**base, weight_kg=3.0)
    with pytest.raises(ValidationError):
        Order(**base, weight_kg=2.0)


def test_unknown_fields_are_refused_at_the_boundary():
    with pytest.raises(ValidationError):
        api.AcceptRequest.model_validate({"pingId": "p", "volunteerId": "someone-else"})


# ---------------------------------------------------------------- privacy


def test_volunteer_views_never_carry_otp_fields():
    for model in (api.PingView, api.VolunteerOrderView):
        assert not [f for f in model.model_fields if "otp" in f], model.__name__


def test_login_response_hides_email():
    for model in (api.AuthTokens, api.NewPasswordChallenge):
        assert "email" not in model.model_fields


# ---------------------------------------------------------------- state machine


def test_every_live_status_has_a_way_out_and_terminals_have_none():
    sources = {frm for frm, _ in TRANSITIONS}
    assert sources.isdisjoint(TERMINAL)
    assert set(S) - TERMINAL <= sources


@pytest.mark.parametrize(
    "frm,to,actor,ok",
    [
        (S.CONFIRMED, S.TRIP_STARTED, Actor.VOLUNTEER, True),
        (S.CONFIRMED, S.COMPLETED, Actor.VOLUNTEER, False),  # no skipping steps
        (S.AT_WAREHOUSE, S.WH_VOLUNTEER_REACHED, Actor.VOLUNTEER, False),  # warehouse's button
        (S.WH_VOLUNTEER_REACHED, S.AWAITING_VOLUNTEER, Actor.VOLUNTEER, True),  # cancel before Goods given
        (S.GOODS_GIVEN, S.AWAITING_VOLUNTEER, Actor.VOLUNTEER, False),  # goods are with the volunteer
        (S.GOODS_GIVEN, S.CANCELLED, Actor.ADMIN, False),
        (S.GOODS_GIVEN, S.UNRESOLVED, Actor.ADMIN, True),
        (S.UNRESOLVED, S.RETURNED, Actor.WAREHOUSE, True),
        (S.UNRESOLVED, S.LOST, Actor.WAREHOUSE, False),
    ],
)
def test_transitions(frm, to, actor, ok):
    assert can_transition(frm, to, actor) is ok


# ---------------------------------------------------------------- ids and rounds


def test_bundle_ids_avoid_confusable_characters():
    assert not set("01OIL") & set(BUNDLE_ID_ALPHABET)
    assert all(is_bundle_id(new_bundle_id()) for _ in range(200))
    assert not is_bundle_id("A0B1C2")


def test_rounds_overlap_and_loosen():
    for a, b in zip(ROUNDS, ROUNDS[1:]):
        assert b.band_min_km == a.band_max_km - 1  # 1 km overlap (§8.1)
        assert b.weight_tolerance > a.weight_tolerance
        assert b.distance_tolerance >= a.distance_tolerance
    assert [r.extra_trips for r in ROUNDS] == [0, 0, 0, 1]  # FR-8.2b
