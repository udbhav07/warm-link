# Warm Link: Functional Requirements (v1)

Status: draft for review
Scope: what the system must do in v1. How it is built is decided separately.

Items tagged **[proposed]** were filled in during drafting and are not yet agreed. Accept, change or cut each one.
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

---

## 2. Roles and accounts

**FR-2.1** There are four roles: Admin, Volunteer, Warehouse, Shelter.

**FR-2.2** One shared login page and one shared signup page serve all roles. Signup asks the user to pick a role, then shows the fields for that role.

**FR-2.3** Admin accounts cannot be created from the public signup page. **[proposed]** They are seeded at deploy time.

**FR-2.4** Login is by phone number (or email) plus password. **[proposed]** Phone/email verification is a next-version feature (FR-11).

**FR-2.5** Phone number is mandatory for every role, since the call buttons depend on it.

**FR-2.6** **[proposed]** Warehouse and Shelter accounts start in "Pending approval" and cannot take part in allocation until an Admin approves them. Volunteers are active straight after signup.

**FR-2.7** A user can view and edit their own profile after signup. Changes apply from the next agent run.

---

## 3. Volunteer

### 3.1 Signup fields

| Field | Rule |
|---|---|
| Name | Required |
| Phone number | Required, unique |
| Password | Required |
| Stay locations | At least 1. Each has a label ("Home", "College") and a map-picked point. **[proposed]** max 3 |
| Carry capacity per trip (kg) | Required, fixed number |
| Max trip distance, warehouse → shelter (km) | Required |
| Max distance, any stay location → warehouse (km) | Required |
| Trips per day (approx.) | Required, whole number ≥ 1 |

### 3.1a Availability

**FR-3.0** The volunteer home screen has an **Available** on/off toggle. While it is off, the volunteer's data is not sent to any agent: they are left out of Agent-1's volunteer supply (FR-7.1) and out of Agent-2/3 pings (FR-8).
- An Accept from a volunteer whose toggle is off is refused, so open pings don't need to be withdrawn.
- Turning it off does not cancel a delivery already confirmed. To drop that, use FR-3.7.
- **[proposed]** The toggle defaults to on after signup.

### 3.2 Receiving and accepting pings

**FR-3.1** The volunteer gets a ping only when all of these are true:
- the warehouse is within the current round's radius band of one of their stay locations (§8),
- that distance is also within the volunteer's own max stay→warehouse distance,
- the warehouse→shelter distance is within the volunteer's max trip distance,
- the order weight is within their carry capacity,
- their Available toggle is on (FR-3.0),
- they have trips left today: confirmed orders for today < trips per day. The count resets at midnight IST. **[proposed]** Each confirmed order counts as one trip, even if it is later grouped (FR-3.4b).

**FR-3.2** A ping shows the warehouse area, the shelter area, both distances, the order weight, the piece count and the response deadline. It has **Accept** and **Dismiss** buttons.

**FR-3.3** A ping expires 30 minutes after it is sent. No answer counts as Dismiss.

**FR-3.4** Several volunteers can be pinged for the same order. After Accept, the volunteer sees "Waiting for confirmation". Only one volunteer is confirmed: the first accept wins, even when two or more accept at the same moment. Every other volunteer who accepted sees "Another volunteer has taken this order, thanks". How the single winner is chosen idempotently is open (Q7).

**FR-3.4a** A volunteer can hold several confirmed orders at once, since orders may be confirmed well before the actual delivery. The **My orders** page lists every confirmed order with its warehouse, shelter, weight and status.

**FR-3.4b** From My orders, the volunteer can group orders into one trip when all of these are true:
- they come from the same warehouse, or from warehouses within **[proposed]** 2 km of each other,
- they go to the same shelter, or to shelters within **[proposed]** 2 km of each other,
- their total weight is within the volunteer's carry capacity.

**FR-3.5** Once confirmed, the volunteer sees **Call warehouse** and **Call shelter** buttons, which open the phone dialer.

**FR-3.6** Exact addresses and phone numbers of the warehouse and shelter are shown only after confirmation. **[proposed]** Pings show the area only.

### 3.3 Delivery flow (volunteer side)

Each screen below replaces the one before it. For a grouped trip (FR-3.4b), DF-3 to DF-5 run once per warehouse and DF-7 to DF-11 once per shelter. Each order keeps its own OTP.

- **DF-1** The volunteer taps **Start trip** on an order or group. **Go to warehouse** shows the bundle list (Bundle ID × quantity), a **Call warehouse** button, and **Open in Maps**, which opens the default maps app with directions to the warehouse.
- **DF-2** Live location is sent to the backend through AWS Location Service device tracking from Start trip until the delivery ends (FR-9.2).
- **DF-3** When the volunteer's tracked position is within 100 m of the warehouse, the **Reached warehouse** button appears. Before that it is hidden.
- **DF-4** After the volunteer taps it, the screen shows "Waiting for warehouse". The warehouse manager taps **Volunteer reached**, hands over the goods, and taps **Goods given**.
- **DF-5** The volunteer checks the goods against the bundle list and taps **Goods received**.
- **DF-6** **Go to shelter**: shows **Call shelter** and **Open in Maps** for the shelter.
- **DF-7** When the tracked position is within 100 m of the shelter, the **Reached shelter** button appears.
- **DF-8** After the volunteer taps it, the screen shows "Waiting for shelter". The shelter taps **Volunteer reached**.
- **DF-9** The **Goods delivered** button appears. The volunteer taps it.
- **DF-10** The screen asks for a 6-digit OTP. The shelter reads the OTP shown on its own device aloud, and the volunteer types it in.
- **DF-11** A correct OTP marks the delivery **Completed** and shows a thank-you screen. **[proposed]** After 5 wrong attempts the delivery is flagged to Admin.

**FR-3.7** **[proposed]** The volunteer can cancel before **Goods received**, with a reason. The order then goes back to the current round (§8) and the warehouse is notified. After **Goods received**, the volunteer cannot cancel in the app and has to call the shelter or Admin.

**FR-3.8** **[proposed]** If the volunteer hasn't reached the warehouse by the pickup deadline (Q8), the warehouse can mark them "No-show". The order goes back to the current round.

**FR-3.9** The volunteer can see a history of past deliveries.

---

## 4. Warehouse

### 4.1 Signup fields

Warehouse name, manager name, phone, password, state, and an address with a map-picked point. **[proposed]** Opening hours are a next-version feature.

### 4.2 Inventory

**FR-4.1** **Add bundle**:
- Category: a dropdown of Bedsheets, Blankets, Shirts, Pants, Sweaters, Others.
- If Others is picked, a required text box (≤ 50 characters) describes it.
- Size: a dropdown whose options depend on the category (FR-4.2).
- **[proposed]** Type: optional free text (≤ 30 characters), for example "T-shirt" or "Woollen". It lets the warehouse meet type preferences (FR-4.7a).
- Count: the number of pieces in the bundle, ≥ 1.

**FR-4.2** **[proposed]** Sizes by category:

| Category | Sizes |
|---|---|
| Shirts, Pants, Sweaters | Kids S/M/L, Adult S/M/L/XL/XXL |
| Bedsheets, Blankets | Single, Double |
| Others | Free text (≤ 20 characters) |

**FR-4.3** For each bundle the system assigns a 6-character alphanumeric Bundle ID that is unique across the whole system. **[proposed]** Confusable characters (0/O, 1/I/L) are left out so the IDs are easy to chalk on and read back.

**FR-4.4** After adding a bundle, the manager sees its Bundle ID in large type so they can write it on the goods. **[proposed]** The IDs can also be printed as a list.

**FR-4.5** A bundle keeps a count of Available pieces. An order takes a quantity from a bundle, and that quantity moves through **Reserved** (in an order), then **Handed over** (goods given), then **Delivered**. A quantity that goes back to inventory is added back to Available. When an order takes part of a bundle, the manager packs that many pieces and labels them with the same Bundle ID.

**FR-4.6** The manager can view inventory filtered by category, size and type, with the Available and Reserved counts. A bundle with nothing Reserved can be edited or deleted.

### 4.3 Orders and deliveries

**FR-4.7** After each Agent-1 run (5 AM and 5 PM), the warehouse gets a "Pack these orders" notification. This is a separate notification, not a volunteer ping. Each order is one box for one shelter, with its bundle list and any type preference (FR-4.7a).

**FR-4.7a** When the shelter's instructions ask for a specific type (for example "10 shirts, if possible 5 of them T-shirts"), the order shows that preference. While packing, the manager can swap a line for another Available bundle of the same category and size that matches the type. If none is in stock, they send what was allocated. Swaps are allowed until **Goods given**.

**FR-4.8** When a volunteer is confirmed for an order, the warehouse is notified with the volunteer's name, the bundle list and a **Call volunteer** button. The volunteer's live location is shown once the trip has started (DF-2).

**FR-4.9** The warehouse has a **Deliveries** list (orders waiting for a volunteer, confirmed, at the warehouse, handed over) and a detail screen for each delivery showing the shelter, bundles, volunteer, status and live location. The manager can go back and forth between the list and the detail screens.

**FR-4.10** On the detail screen:
- **Volunteer reached** is enabled only after the volunteer has tapped Reached warehouse.
- **Goods given** is enabled only after Volunteer reached.

**FR-4.11** When the volunteer taps **Goods received**, the order's quantities leave the warehouse's inventory and the delivery leaves its active list. **[proposed]** It stays readable under History.

---

## 5. Shelter

### 5.1 Signup fields

Shelter name, contact person, phone, password, state, address with a map-picked point. **[proposed]** Also the approximate number of people housed, which Agent-1 uses to weigh fairness.

### 5.2 Requests

**FR-5.1** A shelter raises a request made of line items. Each line has a category (same list as FR-4.1, with Others ≤ 50 characters), a size (same as FR-4.2) and a quantity.

**FR-5.2** Every request has a required **Instructions** box in natural language, explaining what is urgent and why (for example "2 sweaters are urgent, 2 people are sick from the cold"). It can also ask for a specific type (for example "if possible, 5 of the 10 shirts as T-shirts"). Agent-1 parses it for urgent items and type preferences (FR-7.3). **[proposed]** 500 characters max.

**FR-5.3** Request states: **Open**, **Partly fulfilled**, **Fulfilled**, **Cancelled**. Quantities still outstanding stay open for later Agent-1 runs.

**FR-5.4** **[proposed]** The shelter can edit or cancel the parts of a request that are not yet in an order.

### 5.3 Receiving

**FR-5.5** The shelter sees incoming deliveries with the volunteer's name, bundle list, live location and a **Call volunteer** button.

**FR-5.6** After the volunteer taps Reached shelter, the shelter's **Volunteer reached** button is enabled.

**FR-5.7** When the volunteer taps Goods delivered, the shelter's screen shows the 6-digit OTP for that delivery. It is generated per delivery and **[proposed]** stays valid for 30 minutes, with regeneration allowed.

**FR-5.8** **[proposed]** The shelter can report a problem with a completed delivery (missing or wrong items). The report goes to Admin.

---

## 6. Admin

All agreed:

**FR-6.1** Approve or reject Warehouse and Shelter signups.

**FR-6.2** View every user, request, order and delivery, with filters.

**FR-6.3** View each agent run: when it ran, its inputs, the orders it created, and the reasoning it gave (FR-7.4).

**FR-6.4** Trigger any agent manually. This is needed for the demo and for testing.

**FR-6.5** Handle flagged cases (OTP lockout, problem reports, no-shows) and cancel a delivery, which sends its bundle quantities back to inventory.

**FR-6.6** Deactivate a user.

---

## 7. Agent-1: Allocation (5:00 AM and 5:00 PM)

**FR-7.0** Scope: Agent-1 only decides **which bundle quantities go from which warehouse to which shelter**, and splits each warehouse → shelter allocation into orders (boxes). It does not pick volunteers. That is Agent-2/3's job.

**FR-7.0a** Each run starts one Agent-1 instance per state, so no single instance gets too much data. An instance gets only its state's warehouses, shelters, open requests and bundles, plus the volunteers who could serve them. **[proposed]** No goods cross state lines in v1.

**FR-7.1** Inputs (for one state):
- all open request quantities and their instructions text,
- all bundles with Available pieces, with their warehouse,
- warehouse and shelter locations,
- volunteer supply for each warehouse → shelter pair: the count and carry capacities of volunteers who can deliver on that pair. That means their Available toggle is on (FR-3.0; volunteers with it off are never sent), one of their stay locations is within 15 km of the warehouse (§8.1) and within their own max stay→warehouse distance, and the pair's distance is within their max trip distance.

**FR-7.2** Output: one single, final allocation per run, which is a list of orders. Each order is one warehouse → one shelter, with specific Bundle IDs and quantities, an estimated weight, and any type preference for the warehouse (FR-4.7a). Those quantities are moved to Reserved. There are no drafts or second passes visible to users.

**FR-7.3** Fairness rules (to agree on):
- Urgency and type preferences come from the instructions text, which the AI parses. The most urgent needs are served first.
- **[proposed]** Spread items across shelters before fully serving one: no shelter gets a second unit of a line until every shelter with that line has one, unless urgency overrides.
- **Choosing between warehouses:** when the same goods (category and size) are available at more than one warehouse, Agent-1 weighs the volunteer supply for each warehouse → shelter pair (FR-7.1) together with the distance, and divides the quantity between warehouses accordingly. A pair with no volunteer supply is never used.
- **Weight-based splitting:** when an allocation's estimated weight (FR-7.3a) is more than the volunteers for that pair can carry in one trip, it is split into several orders, each within a capacity those volunteers actually have.
- **[proposed]** Size must match exactly. No substitutes in v1.

**FR-7.3a** Weight is never entered by anyone. Agent-1 estimates each piece's weight from its category, size, type and, for Others, the description (for example an adult blanket ≈ 1.5 kg, a shirt ≈ 0.3 kg). It multiplies by quantity and sums these into an estimated order weight, which is matched against volunteer carry capacity (FR-3.1) and shown on pings as "≈ X kg".

**FR-7.3b** Accuracy: before anything is saved, the system checks Agent-1's output and rejects it if any of these fail:
- every Bundle ID exists and belongs to the stated warehouse,
- no bundle is allocated more pieces in total than it has Available,
- no shelter gets more of a line than it has open,
- every order's warehouse → shelter pair has at least one volunteer who can deliver on it and carry the order's weight,
- every order has a reason.

On rejection, the agent is re-run with the list of errors. **[proposed]** After 3 rejections the run is marked failed, nothing is saved, and Admin is alerted.

**FR-7.4** For each order, Agent-1 stores a short human-readable reason (for example "Shelter B: 2 adult-M sweaters marked urgent (illness); nearest stock at Warehouse 3"). Admin sees it, and **[proposed]** the shelter does too.

**FR-7.5** Agent-1 finishes, notifies warehouses (FR-4.7) after both the 5 AM and 5 PM runs, and stops.

---

## 8. Volunteer matching: Agent-2 and Agent-3

### 8.1 Radius bands

There are four rounds per order, measured from the volunteer's stay location to the warehouse:

| Round | Band | Run by |
|---|---|---|
| 1 | 0–5 km | Agent-2 |
| 2 | 5–8 km | Agent-3 |
| 3 | 8–10 km | Agent-3 |
| 4 | 10–15 km | Agent-3 |

So each order can be offered up to four times, each time to a different set of volunteers.

### 8.2 Agent-2 (8:00 AM and 6:00 PM)

**FR-8.1** For every order not yet assigned, Agent-2 finds the eligible volunteers in Round 1 (FR-3.1) and hands the list to the system, which pings them. Then Agent-2 stops.

**FR-8.2** **[proposed]** Each order pings at most 10 volunteers per round, nearest first, so a few nearby people aren't flooded.

### 8.3 Agent-3 (loop)

**FR-8.3** After a round closes (when its ping window from FR-3.3 expires), each order still without a volunteer moves to the next band. Agent-3 picks the eligible volunteers for that band, hands the list to the system, which pings them, and Agent-3 stops. The loop repeats until every order is either confirmed or past Round 4.

**FR-8.4** A volunteer already pinged for an order is not pinged again for it in a later round.

**FR-8.5** After Round 4 (10–15 km), an order with no volunteer is cancelled. Its bundle quantities go back to Available, its request quantities go back to Open, and the next Agent-1 run retries them. The warehouse and shelter are notified.

**FR-8.6** Quiet hours: no pings are sent between 10 PM and 6 AM. If a round would run past 10 PM, the order is cancelled (as in FR-8.5) and goes into the 5 AM Agent-1 run. This only affects orders that re-enter the rounds late because of a volunteer cancellation or a no-show.

**FR-8.7** An order cancelled by a volunteer (FR-3.7) or marked as a no-show (FR-3.8) re-enters the band it was in.

> Note: only Agent-1 needs judgement from an AI. Agent-2 and Agent-3 are fixed rules (distance and filters), and they can be plain scheduled jobs.

---

## 9. Location and notifications

**FR-9.1** Distances: **[proposed]** straight-line distance for matching, and real routing only inside the maps app the volunteer opens.

**FR-9.2** Live volunteer tracking uses AWS Location Service. It runs only from Start trip (DF-1) until the delivery is Completed or cancelled, and never otherwise. It must keep working while the app is in the background.

**FR-9.3** The 100 m check that unlocks "Reached warehouse" or "Reached shelter" is a distance check between the volunteer's last tracked position and the place. The app uses it to show the button, and the server checks it again when the button is tapped.

**FR-9.4** Notifications (**[proposed]** in-app plus push, with SMS as a fallback for pings):
- Volunteer: ping, confirmed, not needed, delivery cancelled.
- Warehouse: pack these orders (after both Agent-1 runs), volunteer confirmed, volunteer arriving, order cancelled.
- Shelter: order allocated, volunteer on the way, delivered, order cancelled.
- Admin: flags.

**FR-9.5** All times are IST.

---

## 10. Non-functional (v1)

- **[proposed]** A mobile-first web app, wrapped with Capacitor for the volunteer's background location (FR-9.2) and push, so the hackathon build is one codebase for all four roles.
- Phone numbers and live locations are shown only to the parties of an active delivery.
- Every state change is logged with who made it and when, so the delivery timeline can be audited.

---

## 11. Next version (out of scope for v1)

- Phone and email verification (OTP at signup)
- Voice input for shelter instructions
- Volunteer availability windows and time slots
- Warehouse opening hours
- Size substitution (for example L for M)
- Ratings and feedback
- Possibly a native mobile app in place of the Capacitor-wrapped web app, if needed

---

## 12. Decisions

- **Q2. ID per bundle.** One Bundle ID per bundle of goods with the same category, size and type, with a piece count (FR-4.1, FR-4.5).
- **Q4. Ping window** is 30 minutes (FR-3.3).
- **Q5. Pack notification** goes to warehouses after both Agent-1 runs, as its own notification, not a ping (FR-4.7).
- **Q6. Admin scope** in §6 is agreed.

## 13. Open questions

**Q7. Choosing one volunteer idempotently.** When two or more volunteers accept the same order at the same moment, exactly one must win (FR-3.4), and a retried Accept from the winner must not be told it lost. How is the winner chosen? One option: a conditional write that sets the order's volunteer only if it is still empty, so the database picks the winner, and the Accept request carries the ping ID so a retry by the same volunteer returns success.

**Q8. Pickup deadline.** Now that volunteers can hold orders well ahead of delivery (FR-3.4a), by when must a confirmed order be picked up? FR-3.8's no-show depends on it.
