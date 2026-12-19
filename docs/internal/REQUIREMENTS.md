# Warm Link: Functional Requirements (v1)

Status: draft for review
Scope: what the system must do in v1. How it is built is decided separately.

Items that were filled in during drafting, formerly tagged as proposed, were all accepted as v1 decisions on 2026-12-19 (nothing is cut). Tunable numbers among them stay configurable (IMPLEMENTATION-PLAN §2.5).
Items under "Open questions" need a decision before build.

---

## 1. Glossary

| Term | Meaning |
|---|---|
| Warehouse | A distribution house that holds donated goods. Run by a warehouse manager. |
| Shelter | A place that requests goods for the people it houses. |
| Volunteer | A registered person who carries goods from a warehouse to a shelter. |
| Admin | A Warm Link operator who oversees the system. |
| Bundle | A set of identical goods (same category, size and type) with one Bundle ID and a piece count, for example "Blankets, Double, 40 pieces". |
| Request | What a shelter asks for: one or more line items plus an instruction note. |
| Order | One box: a set of bundle quantities going from one warehouse to one shelter. Carried by one volunteer. |
| Delivery | An order once a volunteer is confirmed for it. |
| Trip | One run by a volunteer, carrying one order or a group of nearby orders (FR-3.4b). |
| Ping | A notification offering an order to a volunteer, with Accept and Dismiss. |
| Round | One attempt to find a volunteer for an order within one radius band. |
| Stay location | A place where a volunteer usually is (home, college, office). |
| Island | A group of shelters and warehouses that goods can actually move between in this run (FR-7.0a). Built fresh by a separate partitioning step that runs just before each Agent-1 run starts; Agent-1 never builds or changes islands. |

---

## 2. Roles and accounts

**FR-2.1** There are four roles: Admin, Volunteer, Warehouse, Shelter.

**FR-2.2** One shared login page serves all roles. The public signup page is for **Volunteers only** and shows the volunteer fields (§3.1).

**FR-2.3** Warehouse, Shelter and Admin accounts cannot be created from the public signup page. Only an Admin creates them (FR-6.1, FR-6.7). The root admin email, udbhavsai.k@gmail.com, is fixed in the code: when that email signs up and verifies its code, the account becomes Admin instead of Volunteer. The root admin can never be deactivated or lose the Admin role. Other admins are added only by an existing Admin (FR-6.7).

**FR-2.4** Login is by email or phone number, plus password. The server resolves a phone number to its account, because phones are not verified in v1. The email is never sent back to the app, and every failed login (unknown phone, unknown email, wrong password) gets the same error, so the login can't be used to find accounts.

**FR-2.4a** Email is mandatory for every role. Volunteer signup sends a one-time code to the email, and the account can't be used until that code is entered. An account created by an Admin gets a temporary password by email, and the user must set their own password at first login, which proves the email. This is the v1 safety check on who signs up. Phone verification stays v2. A volunteer's email and phone are claimed (made unique) only when the code is entered, so an unverified signup can't block the real owner; unverified signups are deleted after 24 h. An Admin-created account claims them when the Admin creates it.

**FR-2.5** Phone number is mandatory for every role, since the call buttons depend on it.

**FR-2.6** Volunteers are active straight after verifying their email. Warehouse, Shelter and Admin accounts created by an Admin are active once the user sets their own password at first login.

**FR-2.7** A user can view and edit their own profile after signup (or first login, for accounts created by an Admin). Changes apply from the next agent run.

---

## 3. Volunteer

### 3.1 Signup fields

| Field | Rule |
|---|---|
| Name | Required |
| Phone number | Required, unique |
| Email | Required, unique, verified by code at signup (FR-2.4a) |
| Password | Required |
| Stay locations | At least 1. Each has a label ("Home", "College") and a map-picked point. max 3 |
| Carry capacity per trip (kg) | Required, fixed number |
| Max trip distance, warehouse → shelter (km) | Required |
| Max distance, any stay location → warehouse (km) | Required |
| Trips per day (approx.) | Required, whole number ≥ 1 |

### 3.1a Availability

**FR-3.0** The volunteer home screen has an **Available** on/off toggle. While it is off, the volunteer's data is not sent to any agent: they are left out of Agent-1's volunteer supply (FR-7.1) and out of Agent-2/3 pings (FR-8).
- An Accept from a volunteer whose toggle is off is refused, so open pings don't need to be withdrawn.
- Turning it off does not cancel a delivery already confirmed. To drop that, use FR-3.7.
- The toggle defaults to on after signup.

### 3.2 Receiving and accepting pings

**FR-3.1** The volunteer gets a ping only when all of these are true:
- the warehouse is within the current round's radius band of one of their stay locations (§8),
- that distance is also within the volunteer's own max stay→warehouse distance, plus the round's distance tolerance (FR-8.2a),
- the warehouse→shelter distance is within the volunteer's max trip distance, plus the round's distance tolerance (FR-8.2a),
- the order weight is within their carry capacity, plus the current round's weight tolerance (FR-8.2a),
- their Available toggle is on (FR-3.0),
- they have trips left today: confirmed orders for today < trips per day (Round 4 allows one extra, FR-8.2b). The count resets at midnight IST. Each confirmed order counts as one trip, even if it is later grouped (FR-3.4b). A cancel before **Goods given** (by the volunteer, the warehouse or Admin) gives the trip back to the day the order was confirmed. An order that misses its pickup deadline (FR-3.8) does not.

**FR-3.2** A ping shows the warehouse area, the shelter area, both distances, the order weight, the piece count and the response deadline. It has **Accept** and **Dismiss** buttons.

**FR-3.3** A ping is stored on the volunteer's phone for 15 minutes after it is sent, then it disappears and can no longer be accepted. No answer counts as Dismiss. Each round's window is the same 15 minutes, so all four rounds take at most 1 hour.

**FR-3.4** Several volunteers can be pinged for the same order. After Accept, the volunteer sees a loading screen, "Waiting for confirmation". While it shows, the system checks whether the order has already been given to someone else. Accepts for the same order go through a queue one at a time, so one order can never be given to two volunteers. Only one volunteer is confirmed: the first accept wins, even when two or more accept at the same moment. After the loading screen, the winner sees "Confirmed", and every other volunteer who accepted sees "Another volunteer has taken this order, thanks". The winner is chosen as in Q7 (§12).

**FR-3.4a** A volunteer can hold several confirmed orders at once, since orders may be confirmed well before the actual delivery. The **My orders** page lists every confirmed order with its warehouse, shelter, weight and status.

**FR-3.4b** From My orders, the volunteer can group orders into one trip when all of these are true:
- they come from the same warehouse, or from warehouses within 2 km of each other,
- they go to the same shelter, or to shelters within 2 km of each other,
- their total weight is within the volunteer's carry capacity.

**FR-3.5** Once confirmed, the volunteer sees **Call warehouse** and **Call shelter** buttons, which open the phone dialer.

**FR-3.6** Exact addresses and phone numbers of the warehouse and shelter are shown only after confirmation. Pings show the area only.

### 3.3 Delivery flow (volunteer side)

Each screen below replaces the one before it. For a grouped trip (FR-3.4b), DF-3 to DF-5 run once per warehouse and DF-7 to DF-11 once per shelter. Each order keeps its own OTP.

- **DF-1** The volunteer taps **Start trip** on an order or group. **Go to warehouse** shows the bundle list (Bundle ID × quantity), a **Call warehouse** button, and **Open in Maps**, which opens the default maps app with directions to the warehouse.
- **DF-2** Live location is sent to the backend through AWS Location Service device tracking from Start trip until the delivery ends (FR-9.2).
- **DF-3** When the volunteer's tracked position is within 100 m of the warehouse, the **Reached warehouse** button appears. Before that it is hidden, and an **I'm here** button is shown instead, for when GPS can't place them (permission denied, tracker stopped, poor signal indoors). Tapping it lets the warehouse confirm with **Volunteer reached**; the step is marked "GPS unverified" and logged (FR-9.3).
- **DF-4** After the volunteer taps it, the screen shows "Waiting for warehouse". The warehouse manager taps **Volunteer reached**, hands over the goods, and taps **Goods given**.
- **DF-5** The volunteer checks the goods against the bundle list and taps **Goods received**.
- **DF-6** **Go to shelter**: shows **Call shelter** and **Open in Maps** for the shelter.
- **DF-7** When the tracked position is within 100 m of the shelter, the **Reached shelter** button appears. As in DF-3, **I'm here** lets the shelter confirm when GPS can't place the volunteer, marked "GPS unverified".
- **DF-8** After the volunteer taps it, the screen shows "Waiting for shelter". The shelter taps **Volunteer reached**.
- **DF-9** The **Goods delivered** button appears. The volunteer taps it.
- **DF-10** The screen asks for a 6-digit OTP. The shelter reads the OTP shown on its own device aloud, and the volunteer types it in.
- **DF-11** A correct OTP marks the delivery **Completed** and shows a thank-you screen. After 5 wrong attempts the delivery is flagged to Admin.

**FR-3.7** The volunteer can cancel before the warehouse taps **Goods given**, with a reason. The order then goes back to the current round (§8) and the warehouse is notified. After **Goods given** the goods are with the volunteer, so they cannot cancel in the app and have to call the shelter or Admin.

**FR-3.8 Pickup deadline.** Each confirmed order has its own deadline for reaching **Goods given**: the later of
- the run deadline, 30 minutes before the next scheduled Agent-1 run (4:30 PM for orders confirmed between 5 AM and 5 PM, including cold-snap and manual "run now" runs; 4:30 AM for orders confirmed after 5 PM), and
- the accept time plus 90 minutes, so a late accept always gets a real chance to pick up.

At its deadline, an order not yet handed over is cancelled automatically, unless the volunteer is at the warehouse right now (**Reached warehouse** or **Volunteer reached** tapped). That order is skipped and checked again 30 minutes later, and cancelled then only if it is still not handed over. On cancel, its bundle quantities go back to Available and its request lines back to Open, so the next run re-allocates them. The volunteer, warehouse and shelter are notified, and Admin sees it as a no-show. A 5 PM order can be collected overnight only if the warehouse is open, since opening hours are v2.

**FR-3.9** The volunteer can see a history of past deliveries.

---

## 4. Warehouse

### 4.1 Account fields (entered by Admin)

Warehouse name, manager name, phone, email, state, city/district, and an address with a map-picked point. Opening hours are a next-version feature.

### 4.2 Inventory

**FR-4.1** **Add bundle**:
- Category: a dropdown of Bedsheets, Blankets, Shirts, Pants, Sweaters, Others.
- If Others is picked, a required text box (≤ 50 characters) describes it.
- Size: a dropdown whose options depend on the category (FR-4.2).
- Type: optional free text (≤ 30 characters), for example "T-shirt" or "Woollen". It lets the warehouse meet type preferences (FR-4.7a).
- Count: the number of pieces in the bundle, ≥ 1.

When the bundle is saved, Bedrock estimates the weight of one piece from its category, size, type and description, clamps it to a configured range for the category (for example, a blanket is 0.8 to 3 kg), and stores it on the bundle (FR-7.3a). The manager never types a weight. If the Bedrock call fails, the bundle gets the middle of its category's range and is flagged to Admin, so it can still be allocated.

**FR-4.2** Sizes by category:

| Category | Sizes |
|---|---|
| Shirts, Pants, Sweaters | Kids S/M/L, Adult S/M/L/XL/XXL |
| Bedsheets, Blankets | Single, Double |
| Others | Free text (≤ 20 characters) |

**FR-4.3** For each bundle the system assigns a 6-character alphanumeric Bundle ID that is unique across the whole system. Confusable characters (0/O, 1/I/L) are left out so the IDs are easy to chalk on and read back.

**FR-4.4** After adding a bundle, the manager sees its Bundle ID in large type so they can write it on the goods. The IDs can also be printed as a list.

**FR-4.5** Every piece of a bundle is in exactly one state, and the bundle keeps a count for each: **Available**, **Reserved** (in an order), **Handed over** (goods given), **Unresolved** (a delivery cancelled after Goods given, FR-6.5), **Delivered** and **Lost**. The counts always add up to the bundle's total. An order takes a quantity from Available, and that quantity moves through Reserved, then Handed over, then Delivered. A quantity that goes back to inventory is added back to Available. When an order takes part of a bundle, the manager packs that many pieces and labels them with the same Bundle ID.

**FR-4.6** The manager can view inventory filtered by category, size and type, with the count for each state. A bundle can be edited or deleted only when all of its pieces are Available.

### 4.3 Orders and deliveries

**FR-4.7** After each Agent-1 run (5 AM and 5 PM), the warehouse gets a "Pack these orders" notification. This is a separate notification, not a volunteer ping. Each order is one box for one shelter, with its bundle list and any type preference (FR-4.7a).

**FR-4.7a** When the shelter's instructions ask for a specific type (for example "10 shirts, if possible 5 of them T-shirts"), the order shows that preference. While packing, the manager can swap a line for another Available bundle of the same category and size that matches the type. If none is in stock, they send what was allocated. Swaps are allowed until **Goods given**. A swap is all-or-nothing: the old bundle's pieces go back to Available and the new bundle's are Reserved only if it has enough Available. The order weight is recomputed, and the swap is refused if it would exceed the carry capacity of the confirmed volunteer (or, before confirmation, the pair's median capacity).

**FR-4.8** When a volunteer is confirmed for an order, the warehouse is notified with the volunteer's name, the bundle list and a **Call volunteer** button. The volunteer's live location is shown once the trip has started (DF-2).

**FR-4.9** The warehouse has a **Deliveries** list (orders waiting for a volunteer, confirmed, at the warehouse, handed over) and a detail screen for each delivery showing the shelter, bundles, volunteer, status and live location. The manager can go back and forth between the list and the detail screens.

**FR-4.10** On the detail screen:
- **Volunteer reached** is enabled only after the volunteer has tapped Reached warehouse.
- **Goods given** is enabled only after Volunteer reached.

**FR-4.11** When the warehouse taps **Goods given**, the order's quantities move from Reserved to Handed over and stop counting as warehouse stock (FR-4.5). When the volunteer taps **Goods received**, the delivery leaves the warehouse's active list. It stays readable under History.

---

## 5. Shelter

### 5.1 Account fields (entered by Admin)

Shelter name, contact person, phone, email, state, city/district, address with a map-picked point. Also the approximate number of people housed, which Agent-1 uses to weigh fairness.

### 5.2 Requests

**FR-5.1** A shelter raises a request made of line items. Each line has a category (same list as FR-4.1, with Others ≤ 50 characters), a size (same as FR-4.2) and a quantity.

**FR-5.2** Every request has a required **Instructions** box in natural language, explaining what is urgent and why (for example "2 sweaters are urgent, 2 people are sick from the cold"). It can also ask for a specific type (for example "if possible, 5 of the 10 shirts as T-shirts"). 500 characters max.

**FR-5.2a** When the request is submitted (or edited), Bedrock reads the instructions once and stores, for each line, an urgency from 1 to 5 and any type preference. The shelter sees "We read this as: …" and can correct it. Agent-1 uses these stored values and never re-reads the raw text at run time. If the Bedrock call fails, each line gets urgency 3 and no type preference, and the request is flagged to Admin, so it still takes part in the next run.

**FR-5.3** Request states: **Open**, **Partly fulfilled**, **Fulfilled**, **Cancelled**. Quantities still outstanding stay open for later Agent-1 runs.

**FR-5.4** The shelter can edit or cancel the parts of a request that are not yet in an order.

### 5.3 Receiving

**FR-5.5** The shelter sees incoming deliveries with the volunteer's name, bundle list, live location and a **Call volunteer** button.

**FR-5.6** After the volunteer taps Reached shelter, the shelter's **Volunteer reached** button is enabled.

**FR-5.7** When the volunteer taps Goods delivered, the shelter's screen shows the 6-digit OTP for that delivery. It is generated per delivery and stays valid for 30 minutes, with regeneration allowed. Only a hash of the OTP is stored, and only the shelter ever sees the code. Regenerating does not reset the wrong-attempt count (DF-11).

**FR-5.8** The shelter can report a problem with a completed delivery (missing or wrong items). The report goes to Admin.

---

## 6. Admin

All agreed:

**FR-6.1** Create Warehouse and Shelter accounts with their fields (§4.1, §5.1). There is no public signup for them.

**FR-6.2** View every user, request, order and delivery, with filters.

**FR-6.3** View each agent run: when it ran, its inputs, the orders it created, and the reasoning it gave (FR-7.4).

**FR-6.4** Trigger any agent manually. This is needed for the demo and for testing.

**FR-6.5** Handle flagged cases (OTP lockout, problem reports, no-shows, AI and weather fallbacks) and cancel a delivery. A cancel before **Goods given** sends its bundle quantities back to Available. After Goods given the goods are with the volunteer, so a cancel moves them to **Unresolved** (FR-4.5). They go back to Available only when the warehouse taps **Goods returned**; otherwise Admin marks them **Lost**. Either way the shelter's request lines reopen, so the next run sends the goods again.

**FR-6.6** Deactivate a user.

**FR-6.7** Create an Admin account (name, phone, email). An Admin other than the root admin (FR-2.3) can be removed by deactivating them (FR-6.6).

---

## 7. Agent-1: Allocation (5:00 AM and 5:00 PM)

**FR-7.0** Scope: Agent-1 only decides **which bundle quantities go from which warehouse to which shelter**, and splits each warehouse → shelter allocation into orders (boxes). It does not pick volunteers. That is Agent-2/3's job.

**FR-7.0a** Before Agent-1 starts, a separate partitioning step splits the run's data into **delivery islands**. It finishes first, and each Agent-1 instance only receives its own island (or batch of islands) to allocate:
- Shelters with open requests and warehouses with matching stock are linked when at least one available volunteer can deliver on that pair (FR-7.1). Each group of linked places is one island. Goods can never move between islands, so allocating an unsplit island on its own loses nothing.
- An island with more than 40 shelters is split into tightly linked sub-areas (community detection), so the fewest good pairs are lost. The pairs cut by a split aren't usable in that run and are logged on the run record.
- Small islands are batched together into one Agent-1 instance up to the same size limit.
- State and city/district are labels for admin views and fallbacks, not hard walls.

**FR-7.1** Inputs (for one instance). Input is kept small on purpose:
- all open request quantities, with the urgency and type preference already read from the instructions (FR-5.2a). The raw instructions text is not sent,
- all bundles with Available pieces, with their warehouse,
- warehouse and shelter locations,
- volunteer supply for each warehouse → shelter pair: the count and carry capacities of volunteers who can deliver on that pair. That means their Available toggle is on (FR-3.0; volunteers with it off are never sent), one of their stay locations is within 15 km of the warehouse (§8.1) and within their own max stay→warehouse distance + 15%, and the pair's distance is within their max trip distance + 15% (the loosest round, FR-8.2a).
- Volunteers are sent as counts and capacity figures per pair, never as individual records. A volunteer who can serve several pairs is counted on each of them, so per-pair counts overstate real capacity. This is accepted for v1: orders nobody takes go back to inventory after Round 4 (FR-8.5).
- Request lines with no matching stock in the island, and bundles nobody asked for, are left out.
- Identical bundles (same category, size, type) at one warehouse are merged into one row. After packing, each merged row is turned back into Bundle IDs, using the bundles with the most Available pieces first, so each order lists as few Bundle IDs as possible.
- Urgency, type preference and piece weight come pre-computed (FR-5.2a, FR-4.1).

**FR-7.2** Output: one single, final allocation per run, which is a list of orders. Each order is one warehouse → one shelter, with specific Bundle IDs and quantities, an estimated weight, and any type preference for the warehouse (FR-4.7a). Those quantities are moved to Reserved. There are no drafts or second passes visible to users.

**FR-7.3** How one run decides:
1. **Rank needs (code).** This step runs in two passes, and both only count stock the shelter can actually receive: stock at a warehouse that has a volunteer pair with that shelter. When a piece is counted, it comes off that warehouse's reachable stock, starting with the warehouse that has the lowest reference cost (step 2). So two shelters are never counted against the same piece.
   - **Pass A, minimum share:** every shelter with an open line gets one piece of its most urgent line before any shelter gets a second piece. Shelters take their turns in order of their top urgency.
   - **Pass B, by priority:** the remaining pieces go out one at a time by `priority = 3·urgency + 1·min(days_waiting, 7) + 2·(1 − shelter_fill_ratio)`, recomputed after each piece. `shelter_fill_ratio` is the share of that shelter's open demand covered so far in this run.
   - Worked example: shelter X has a 10-piece urgency-5 line, and shelter Y a 10-piece urgency-1 line, with 6 pieces in stock. Pass A gives X 1 and Y 1. In Pass B, X scores 15+2·0.9 = 16.8 and Y scores 3+2·0.9 = 4.8, so X takes the remaining 4. Result: X 5, Y 1. Urgency dominates, but nobody gets zero.
   - Weights, the days cap and the reference-cost factor are configurable (IMPLEMENTATION-PLAN §2.5).
   - Ties, so every run is repeatable: Pass A takes shelters by highest top urgency, then longest wait, then shelter ID, and uses the shelter's most urgent line (lowest line number on a tie). Pass B breaks priority ties by longer wait, then shelter ID, then line number. A piece comes from the reachable warehouse with the lowest reference cost, then the shortest distance, then the warehouse ID. Days waiting is whole days since the request was created, capped at 7.
2. **Pick warehouses (AI).** For each ranked line, the agent gets the candidate warehouses that hold the goods, each with distance, stock and volunteer supply for the pair, and a reference cost `distance × (1 + 3 / volunteers_for_pair)`. The agent chooses the warehouse (or splits the quantity across several) and can depart from the lowest cost when it has a reason (for example, keeping one shelter's goods in fewer boxes). These pairs are never offered:
   - a pair with no volunteer supply,
   - a pair where no volunteer can carry even one piece of that bundle.

   If the agent picks fewer pieces than the ranked quantity, that is accepted, and the rest stays Open for the next run.
3. **Pack boxes (code).** For each warehouse → shelter pair, pieces are packed heaviest first into boxes no heavier than the median carry capacity of that pair's volunteers, so at least half of them can take any box. A single piece heavier than the median gets its own box, up to the pair's maximum capacity. A pair gets no more boxes in a run than it has volunteers. Pieces that don't fit under that cap stay Open for the next run.
4. **Write reasons (AI).** One short reason per order (FR-7.4).
- Size must match exactly. No substitutes in v1.

**FR-7.3a** Weight is never entered by anyone. Each piece's weight is estimated once by Bedrock when the bundle is saved (FR-4.1), from its category, size, type and, for Others, the description (for example an adult blanket ≈ 1.5 kg, a shirt ≈ 0.3 kg). Agent-1's code multiplies by quantity and sums these into an estimated order weight, which is matched against volunteer carry capacity (FR-3.1) and shown on pings as "≈ X kg".

**FR-7.3b** Accuracy: the full check runs after packing and reasons, before anything is saved. It rejects the run if any of these fail:
- every Bundle ID exists and belongs to the stated warehouse,
- no bundle is allocated more pieces in total than it has Available,
- no shelter gets more of a line than it has open,
- every order's warehouse → shelter pair has at least one volunteer who can deliver on it and carry the order's weight,
- every order has a reason.

Only errors in the AI's warehouse picks go back to the agent, with the list of errors, up to 3 tries. Packing and weight rules hold by construction in code, so they never trigger an AI retry. After 3 rejected picks, the run uses rank's own default warehouse picks (FR-7.3 step 1), which pass these checks by construction. The run is marked "AI fallback", the reasons say "default pick", and Admin is alerted. A run is marked failed, with nothing saved, only if the full check fails on code-built output.

**FR-7.3c Saving safely.** Each order is saved only if its bundles still have enough Available pieces and its request lines still have enough Open pieces at save time (a manager edit or another run may have changed them). An order that fails this is skipped, its pieces stay Open for the next run, and the run is marked "partial" for Admin. Only one Agent-1 run saves at a time. A run that starts while another holds the lock waits and retries.

**FR-7.4** For each order, Agent-1 stores a short human-readable reason (for example "Shelter B: 2 adult-M sweaters marked urgent (illness); nearest stock at Warehouse 3"). Admin sees it, and the shelter does too. If the reason step fails or leaves an order out, a template reason is built from the decision trace (shelter, lines, urgency, warehouse, distance), and the run goes on.

**FR-7.5** Agent-1 finishes, notifies warehouses (FR-4.7) after both the 5 AM and 5 PM runs, and stops.

**FR-7.6 Cold-snap run.** Every 3 hours the system checks the overnight forecast minimum for each district that has shelters. A district is in a cold snap when, following the India Meteorological Department's (IMD) cold-wave rule for the plains, either:
- the forecast minimum is **≤ 4 °C**, or
- the forecast minimum is **≤ 10 °C and at least 4.5 °C below** that district's average minimum over the past 7 days. (IMD compares against the long-term normal. The 7-day average is a v1 simplification, so in a long cold wave only the ≤ 4 °C arm keeps firing.)

Both thresholds are configurable. On a cold snap:
- every open Blankets and Sweaters line at that district's shelters, including lines opened during the snap, gets urgency +2 (capped at 5) while the snap is active. The boost is added when Agent-1 reads the lines and is never stored on them,
- the snap ends at the first 3-hourly check where neither condition holds, or after **48 h** at most, whichever comes first, and the boost stops applying,
- an extra Agent-1 run, followed straight away by Agent-2 pings, starts only outside quiet hours (from 6 AM) and only when at least **4 h** remain before both the next scheduled run and 10 PM. With the defaults, that's 6 AM to 1 PM. (The rule also allows 5 PM to 6 PM, but the checks run at 00:00, 03:00 … 21:00 IST, so none lands there. An evening snap is picked up by the 5 PM run, which already applies the boost.) The 4 h covers 1 h of rounds and leaves about 2.5 h for a Round-4 volunteer to reach the warehouse before the 4:30 PM deadline (FR-3.8). At other times no extra run starts, and the next scheduled run uses the boost,
- the extra run covers only the islands that contain that district's shelters, not the whole system,
- a snap ended by the 48 h cap can't start again until a check where neither condition holds,
- a run delayed by the run lock (FR-7.3c) checks this window again before it starts, and is skipped if the window has closed,
- at most one cold-snap run per **district** every 12 hours, tracked by the district's last cold-snap time,
- the order reasons say "cold-wave alert" so Admin and the shelter can see why.
Admin can also trigger a simulated cold snap for a district (FR-6.4), for the demo. If the forecast can't be fetched, Admin is flagged, since no cold snap can trigger while it's down.

---

## 8. Volunteer matching: Agent-2 and Agent-3

### 8.1 Radius bands

There are four rounds per order. The band is only the distance from the volunteer's stay location to the warehouse; the warehouse→shelter distance is never part of the band:

| Round | Band (stay → warehouse) | Run by |
|---|---|---|
| 1 | 0–5 km | Agent-2 |
| 2 | 4–8 km | Agent-3 |
| 3 | 7–12 km | Agent-3 |
| 4 | 11–15 km | Agent-3 |

The bands overlap by 1 km, so nobody falls between two rounds. A volunteer in an overlap is pinged only in the first round that reaches them (FR-8.4). So each order can be offered up to four times, each time to a different set of volunteers.

### 8.2 Agent-2 (right after each Agent-1 run)

**FR-8.1** Agent-2 starts as soon as an Agent-1 run ends (scheduled, cold-snap or manual), and handles only that run's orders. If the run ends during quiet hours (FR-8.6), as the 5 AM run does, Agent-2 waits until 6 AM. For every order from that run that has not started Round 1, Agent-2 finds the eligible volunteers in Round 1 (FR-3.1) and hands the list to the system, which pings them. Then Agent-2 stops. Orders already in Rounds 2 to 4 belong to Agent-3 and are never restarted.

**FR-8.2** Each order pings at most 10 volunteers per round, so a few nearby people aren't flooded. Volunteers who fit all their own limits (carry capacity and both max distances) come first, nearest first, then those who need a tolerance (FR-8.2a), smallest overage first.

**FR-8.2a** A volunteer's carry capacity, max stay→warehouse distance and max trip distance (warehouse→shelter) are approximate preferences, so every round may go a little over them, more in later rounds. An order can be offered to a volunteer only if its weight is at most capacity × (1 + weight tolerance) and each of the two distances is at most that max × (1 + distance tolerance):

| Round | Weight tolerance | Distance tolerance |
|---|---|---|
| 1 | 3% | 10% |
| 2 | 10% | 10% |
| 3 | 15% | 15% |
| 4 | 20% | 15% |

The tolerances never stretch the round's band itself. Agent-3's rounds (2 to 4) get more allowance than Agent-2's Round 1, and the allowance rises as the round number goes up (weight every round, distance from Round 3). The tolerances are configurable.

**FR-8.2b** Volunteer filtering, done by code before the volunteer list is handed to Agent-2 or Agent-3, in every round (1 to 4):
- volunteers whose Available toggle is off right now are removed (FR-3.0),
- Rounds 1 to 3: volunteers who already have as many confirmed orders today as their trips per day (profile field) are removed,
- Round 4: a volunteer can be asked for one order more than their trips per day.

Grouping orders into one trip (FR-3.4b) still uses the plain capacity, because the volunteer chooses it.

### 8.3 Agent-3 (loop)

**FR-8.3** After a round closes (when its ping window from FR-3.3 expires), each order still without a volunteer moves to the next band. Agent-3 picks the eligible volunteers for that band, hands the list to the system, which pings them, and Agent-3 stops. The loop repeats until every order is either confirmed or past Round 4.
- An order moves on only if it is still waiting for a volunteer in the round that just closed, so a duplicate or late trigger can't skip or repeat a round.
- A round with no eligible volunteers moves to the next band at once, without waiting for the ping window.

**FR-8.4** A volunteer already pinged for an order is not pinged again for it in a later round.

**FR-8.5** After Round 4 (11–15 km), an order with no volunteer is cancelled. Its bundle quantities go back to Available, its request quantities go back to Open, and the next Agent-1 run retries them. The warehouse and shelter are notified.

**FR-8.6** Quiet hours: no pings are sent between 10 PM and 6 AM. If a round would run past 10 PM, the order is cancelled (as in FR-8.5) and goes into the 5 AM Agent-1 run. This only affects orders that re-enter the rounds late because of a volunteer cancellation.

**FR-8.7** An order cancelled by a volunteer (FR-3.7) before the pickup deadline re-enters the band it was in, with a fresh ping window, so it keeps moving through the rounds. An order that misses the deadline goes back to inventory (FR-3.8).

> Note: only Agent-1 needs judgement from an AI. Agent-2 and Agent-3 are fixed rules (distance and filters), and they can be plain jobs.

---

## 9. Location and notifications

**FR-9.1** Distances: straight-line distance for matching, and real routing only inside the maps app the volunteer opens.

**FR-9.2** Live volunteer tracking uses AWS Location Service. It runs only from Start trip (DF-1) until the delivery is Completed or cancelled, and never otherwise. It must keep working while the app is in the background.

**FR-9.3** The 100 m check that unlocks "Reached warehouse" or "Reached shelter" is a distance check between the volunteer's last tracked position and the place. The app uses it to show the button, and the server checks it again when the button is tapped. When GPS can't place the volunteer, the **I'm here** path (DF-3, DF-7) lets the warehouse or shelter confirm in person instead, marked "GPS unverified" and logged.

**FR-9.4** Notifications are in-app plus push. Push reaches the Capacitor app, which every role uses (volunteers, warehouse managers and shelters), so the 5 AM "Pack these orders" notice arrives on time. The plain web app stays as a fallback with in-app notifications only, refreshed every 30 s. SMS is v2, because it needs DLT registration in India:
- Volunteer: ping, confirmed, not needed, delivery cancelled.
- Warehouse: pack these orders (after both Agent-1 runs), volunteer confirmed, volunteer arriving, order cancelled.
- Shelter: order allocated, volunteer on the way, delivered, order cancelled.
- Admin: flags.

**FR-9.5** All times are IST.

---

## 10. Non-functional (v1)

- A mobile-first web app, wrapped with Capacitor for the volunteer's background location (FR-9.2) and push, so the hackathon build is one codebase for all four roles.
- Phone numbers and live locations are shown only to the parties of an active delivery.
- Every state change is logged with who made it and when, so the delivery timeline can be audited.

---

## 11. Next version (out of scope for v1)

- Phone number verification (OTP by SMS, which needs DLT registration)
- Voice input for shelter instructions
- Volunteer availability windows and time slots
- Warehouse opening hours
- Size substitution (for example L for M)
- Ratings and feedback
- SMS notifications (after DLT registration)
- Possibly a native mobile app in place of the Capacitor-wrapped web app, if needed

---

## 12. Decisions

- **Q2. ID per bundle.** One Bundle ID per bundle of goods with the same category, size and type, with a piece count (FR-4.1, FR-4.5).
- **Q4. Ping window** is 15 minutes (FR-3.3).
- **Q5. Pack notification** goes to warehouses after both Agent-1 runs, as its own notification, not a ping (FR-4.7).
- **Q6. Admin scope** in §6 is agreed.
- **Q7. One winner:** accepts for one order are queued and handled one at a time, and a conditional write sets the order's volunteer only if it is still empty. The Accept request carries the ping ID, so a retried Accept from the winner returns "confirmed" again (FR-3.4).
- **Q8. Pickup deadline** is 30 minutes before the next scheduled run, after which the order goes back to inventory (FR-3.8).
- **Q9. Bedrock models and region.** The whole stack runs in **ap-south-1 (Mumbai)**. Agent-1's warehouse picks and reasons use **Claude Sonnet 5.5**, which handles the number-heavy trade-offs; the request reader and the weight estimator use **Claude Haiku 5.5**, which is cheaper and fast for short structured extraction. They're called through cross-Region inference profiles (`global.anthropic.claude-sonnet-5-5`, `global.anthropic.claude-haiku-5-5`). Both global profiles are active from Mumbai (checked 2026-12-19). An India-only profile (`in.` prefix, processing stays in Mumbai and Hyderabad) exists for Haiku 5.5 but not for Sonnet 5.5. All four values are configuration (IMPLEMENTATION-PLAN §2.5).

## 13. Open questions

None. All open questions are decided (§12).




