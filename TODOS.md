# TODOS

Deferred from the CEO review of Warm Link v1 (2026-12-18). None of these block the hackathon demo.

## E1 — Live impact map for judges
- **What:** A map view of orders moving from warehouse to shelter, with kg delivered and shelters served.
- **Why:** It makes the impact visible in one glance during the demo pitch.
- **Pros:** The strongest demo moment, and it reuses the tracker and order data.
- **Cons:** It's a new screen plus a map library, built under hackathon time pressure.
- **Context:** The order status and live location already exist (FR-4.9, DF-2). A map can read the Orders table and tracker positions.
- **Effort:** human M / CC S
- **Priority:** P2
- **Depends on:** the delivery flow (build step 5).

## E3 — Volunteer impact card
- **What:** A card on the volunteer's profile showing deliveries, kg and shelters helped.
- **Why:** It keeps volunteers coming back.
- **Pros:** Cheap. The data is already in the delivery history (FR-3.9).
- **Cons:** A new UI on a non-critical path.
- **Context:** Aggregate the Orders rows by volunteerId where status = Completed.
- **Effort:** human S / CC S
- **Priority:** P3
- **Depends on:** FR-3.9 history.

## E4 — Shelter thank-you after OTP
- **What:** A one-tap thank-you that the shelter sends to the volunteer after DF-11.
- **Why:** It closes the emotional loop for volunteers.
- **Pros:** Small and kind.
- **Cons:** It adds a state to the delivery flow.
- **Context:** Hook it on Completed, as a notification to the volunteer.
- **Effort:** human S / CC S
- **Priority:** P3
- **Depends on:** OTP completion.

## E5 — WhatsApp share for unfilled orders
- **What:** After Round 4 fails, let the admin share an order link to WhatsApp groups.
- **Why:** It reaches volunteers outside the app.
- **Pros:** It cuts down orders cancelled by FR-8.5.
- **Cons:** An external integration, plus privacy concerns with public links.
- **Context:** The link opens signup or accept for that order. It must not expose shelter addresses (FR-3.6).
- **Effort:** human M / CC S
- **Priority:** P3
- **Depends on:** Agent-3 rounds.

## E6 — Per-run fairness report
- **What:** In the admin run view (FR-6.3), show the pieces served per shelter versus requested, plus a Gini coefficient.
- **Why:** It answers "how is the AI fair?" with a number.
- **Pros:** It lives in the existing AgentRuns view, and the calculation is small.
- **Cons:** A new metric to explain and test.
- **Context:** Compute it from the run's orders and open lines at save time, and store it on the AgentRuns row.
- **Effort:** human S / CC S
- **Priority:** P2
- **Depends on:** Agent-1 commit (plan §2.1a step 8).
