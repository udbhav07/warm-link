# Contracts

What every part of Warm Link builds against. The code is the source of truth; this page says where things are and records the choices made when writing them down (2026-12-19).

| Contract | Where | Covers |
|---|---|---|
| Table rows | `backend/src/warmlink/shared/models.py` | Every DynamoDB table in plan §3, with the invariants (bundle state counts add up, sizes fit the category, each role has its profile, order weight = sum of lines) |
| Agent-1 → Agent-2/3 handoff | `Order`, `OrderLine` in `models.py` | What Agent-1 writes and matching reads |
| API bodies | `backend/src/warmlink/shared/api.py` | Request and response shapes for HLD §5 |
| Order state machine | `backend/src/warmlink/shared/transitions.py` | Every allowed status step and who may take it; anything else is refused |
| Config names and defaults | `backend/src/warmlink/shared/config.py` | SSM keys under `/warmlink/<env>/`, round table, piece-weight ranges |
| IDs | `backend/src/warmlink/shared/ids.py` | Bundle IDs, order IDs, ping IDs |
| Table keys and index names | `infra/warmlink_infra/stack.py` | Partition and sort keys, GSI names, TTL attributes |
| Seed and expected run | `backend/tests/fixtures/assignment/` | The Assignment: demo seed and the test oracle for rank, islands and packing |

## Rules

- JSON and DynamoDB attribute names are camelCase; Python uses snake_case. Models refuse unknown fields.
- Phones are Indian mobiles in E.164 (`+91` and 10 digits starting 6 to 9).
- Times are ISO 8601 with offset; TTL attributes are epoch seconds (`expiresAtEpoch`).
- Volunteer-facing responses list their fields explicitly and never include OTP data. Addresses and phone numbers appear only after confirmation.
- Login never returns the email, and every login failure has the same error code.

## Choices made while writing the contracts

Check these as a team; each is a one-line change if you disagree.

1. **Volunteer signup in two steps.** The signup screen sends name, email, phone and password to Cognito. Right after the code is confirmed and the volunteer is logged in, the app sends the rest of the §3.1 fields with `PATCH /me`. Cognito's own attributes can't hold stay locations cleanly.
2. **Rank tie-breaks** are now written into FR-7.3, so the code and the fixture agree.
3. **Distances** are straight-line (haversine) km everywhere except live tracking (FR-9.1).
4. **Bundle IDs** use 31 characters (no 0, 1, O, I, L); uniqueness is checked with a conditional write when saving.
5. **Ping ID** is `orderId#volunteerId#rN`, which is also the FIFO deduplication ID for accepts.
6. **AgentRuns run row** uses `instance = "run"`; the `byStarted` index lists runs newest first.
7. **App stack**: React + TypeScript + Vite, with Capacitor 9 for Android.
8. **Piece-weight ranges**: only the blanket range came from the spec; the others in `config.py` are starting values.
