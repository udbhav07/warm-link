# Assignment fixture

The design doc's Assignment: one real city (Hyderabad), 3 warehouses, 6 shelters, 25 volunteers, and one 5 AM run.

| File | What it is |
|---|---|
| `seed.json` | Users, bundles and requests in the contract shapes (`warmlink.shared.models`, camelCase). Also the demo seed. |
| `EXPECTED.md` | The worked run: distances, volunteer supply, islands, rank Pass A and B, boxes. Needs a hand check. |
| `expected.json` | The same result as data, for tests: `islands`, `leftOut`, `rank` (default warehouse picks), `stillOpen`, `boxes`. |

What it exercises:
- **S6 Patancheru** has no usable pair (no volunteer can cover the 13.7 km trip), so it is left out and its line stays open.
- **V23 and V24** have Available off, so they are never counted.
- **V21, V22, V25** have two stay locations; the nearest one counts.
- **W3** has two identical shirt bundles (`X2Y3Z4`, `AB2CD3`), which are merged into one row for ranking.
- **S5** gets its urgency-5 blankets in Pass A, but its sweaters stay open: only W1 can reach S5, and W1's sweaters go to S1's urgency-5 line.
- **S3** asks for 5 T-shirts among 10 shirts; the type preference is carried, but size match is all that ranking checks.

Rules used where the requirements needed a precise reading (now written into FR-7.3):
- distances are straight-line (haversine) km (FR-9.1),
- Pass A order: highest top urgency, then longest wait (capped at 7 days), then shelter ID; each shelter's most urgent line, lowest line number on a tie,
- Pass B ties: higher days waiting, then shelter ID, then line number,
- a piece comes from the reachable warehouse with the lowest reference cost, then shortest distance, then warehouse ID,
- days waiting = whole days between the request's `createdAt` and the run.

Packing here never needs a second box (every pair's load is under its median capacity), so box splitting and the box cap are covered by unit tests with their own inputs, not by this fixture.
