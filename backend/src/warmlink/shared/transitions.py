"""Order state machine (plan §2.4, HLD §3.6).

Every status step is a DynamoDB conditional update from the expected previous status, so this table is the
single source of truth for which steps exist and who may take them. Anything not listed is refused.
"""

from warmlink.shared.enums import Actor, OrderStatus as S

# (from, to) -> actors allowed to make that step
TRANSITIONS: dict[tuple[S, S], frozenset[Actor]] = {
    # matching
    (S.AWAITING_VOLUNTEER, S.CONFIRMED): frozenset({Actor.SYSTEM}),  # accept processor, first accept wins
    (S.AWAITING_VOLUNTEER, S.UNASSIGNED): frozenset({Actor.SYSTEM}),  # after Round 4, or quiet hours (FR-8.5, FR-8.6)
    # delivery flow (DF-1 to DF-11)
    (S.CONFIRMED, S.TRIP_STARTED): frozenset({Actor.VOLUNTEER}),
    (S.TRIP_STARTED, S.AT_WAREHOUSE): frozenset({Actor.VOLUNTEER}),
    (S.AT_WAREHOUSE, S.WH_VOLUNTEER_REACHED): frozenset({Actor.WAREHOUSE}),
    (S.WH_VOLUNTEER_REACHED, S.GOODS_GIVEN): frozenset({Actor.WAREHOUSE}),
    (S.GOODS_GIVEN, S.GOODS_RECEIVED): frozenset({Actor.VOLUNTEER}),
    (S.GOODS_RECEIVED, S.AT_SHELTER): frozenset({Actor.VOLUNTEER}),
    (S.AT_SHELTER, S.SHELTER_VOLUNTEER_REACHED): frozenset({Actor.SHELTER}),
    (S.SHELTER_VOLUNTEER_REACHED, S.AWAITING_OTP): frozenset({Actor.VOLUNTEER}),
    (S.AWAITING_OTP, S.COMPLETED): frozenset({Actor.VOLUNTEER}),  # correct OTP
    (S.AWAITING_OTP, S.OTP_FLAGGED): frozenset({Actor.SYSTEM}),  # 5 wrong codes (DF-11)
    # pickup deadline (FR-3.8): mid-handover statuses get 30 more minutes, enforced by the sweeper
    (S.CONFIRMED, S.EXPIRED): frozenset({Actor.SYSTEM}),
    (S.TRIP_STARTED, S.EXPIRED): frozenset({Actor.SYSTEM}),
    (S.AT_WAREHOUSE, S.EXPIRED): frozenset({Actor.SYSTEM}),
    (S.WH_VOLUNTEER_REACHED, S.EXPIRED): frozenset({Actor.SYSTEM}),
    # unresolved goods (FR-6.5)
    (S.UNRESOLVED, S.RETURNED): frozenset({Actor.WAREHOUSE}),
    (S.UNRESOLVED, S.LOST): frozenset({Actor.ADMIN}),
}

BEFORE_GOODS_GIVEN = (S.CONFIRMED, S.TRIP_STARTED, S.AT_WAREHOUSE, S.WH_VOLUNTEER_REACHED)
AFTER_GOODS_GIVEN = (S.GOODS_GIVEN, S.GOODS_RECEIVED, S.AT_SHELTER, S.SHELTER_VOLUNTEER_REACHED, S.AWAITING_OTP, S.OTP_FLAGGED)

# Volunteer cancel before Goods given puts the order back in its round (FR-3.7).
for _s in BEFORE_GOODS_GIVEN:
    TRANSITIONS[(_s, S.AWAITING_VOLUNTEER)] = frozenset({Actor.VOLUNTEER})
# Admin cancel: before Goods given the stock goes back; after it, the goods are with the volunteer (FR-6.5).
for _s in (S.AWAITING_VOLUNTEER, *BEFORE_GOODS_GIVEN):
    TRANSITIONS[(_s, S.CANCELLED)] = frozenset({Actor.ADMIN})
for _s in AFTER_GOODS_GIVEN:
    TRANSITIONS[(_s, S.UNRESOLVED)] = frozenset({Actor.ADMIN})

TERMINAL = frozenset({S.COMPLETED, S.UNASSIGNED, S.EXPIRED, S.CANCELLED, S.RETURNED, S.LOST})

# Exits that send quantities back to Available and request lines back to Open. LOST reopens the lines too, but its
# pieces go to Lost (FR-6.5).
RETURNS_STOCK = frozenset({S.UNASSIGNED, S.EXPIRED, S.CANCELLED, S.RETURNED})


def can_transition(frm: S, to: S, actor: Actor) -> bool:
    return actor in TRANSITIONS.get((frm, to), frozenset())
