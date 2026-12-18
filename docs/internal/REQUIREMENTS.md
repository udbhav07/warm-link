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
| Item | One physical unit of goods (one blanket, one sweater) with its own Item ID. |
| Request | What a shelter asks for: one or more line items plus an instruction note. |
| Order | One box: a set of items going from one warehouse to one shelter. Delivered in one trip by one volunteer. |
| Delivery | An order once a volunteer is confirmed for it. |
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

**FR-3.0** The volunteer home screen has an **Available** on/off toggle. While it is off, the volunteer is left out of the inputs to every agent: Agent-1's volunteer supply (FR-7.3) and Agent-2/3 pings (FR-8).
- **[proposed]** Turning it off withdraws any open pings for that volunteer.
- Turning it off does not cancel a delivery already confirmed. To drop that, use FR-3.7.
- **[proposed]** The toggle defaults to on after signup.

### 3.2 Receiving and accepting pings

**FR-3.1** The volunteer gets a ping only when all of these are true:
- the warehouse is within the current round's radius band of one of their stay locations (§8),
- that distance is also within the volunteer's own max stay→warehouse distance,
- the warehouse→shelter distance is within the volunteer's max trip distance,
- the order weight is within their carry capacity,
- their Available toggle is on (FR-3.0),
- they have trips left today (confirmed deliveries today < trips per day),
- they have no other delivery in progress. **[proposed]**

**FR-3.2** A ping shows the warehouse area, the shelter area, both distances, the order weight, the item count and the response deadline. It has **Accept** and **Dismiss** buttons.

**FR-3.3** **[proposed]** A ping expires 30 minutes after it is sent. No answer counts as Dismiss.

**FR-3.4** Several volunteers can be pinged for the same order. After Accept, the volunteer sees "Waiting for confirmation". The system confirms the first volunteer who accepted and sends "Not needed, thanks" to the others. **[proposed]** First accept wins.

**FR-3.5** Once confirmed, the volunteer sees **Call warehouse** and **Call shelter** buttons, which open the phone dialer.

**FR-3.6** Exact addresses and phone numbers of the warehouse and shelter are shown only after confirmation. **[proposed]** Pings show the area only.

### 3.3 Delivery flow (volunteer side)

Each screen below replaces the one before it.

1. **Go to warehouse**: shows the item ID list, a **Call warehouse** button, and **Open in Maps**, which opens the default maps app with directions to the warehouse.
2. Live location is sent to the backend through AWS Location Service device tracking from confirmation until the delivery ends (FR-9.2).
3. Within 100 m of the warehouse, the **Reached warehouse** button appears. Before that it is hidden.
4. After the volunteer taps it, the screen shows "Waiting for warehouse". The warehouse manager taps **Volunteer reached**, hands over the goods, and taps **Goods given**.
5. The volunteer checks the items against the ID list and taps **Goods received**.
6. **Go to shelter**: shows **Call shelter** and **Open in Maps** for the shelter.
7. Within 100 m of the shelter, the **Reached shelter** button appears.
8. After the volunteer taps it, the screen shows "Waiting for shelter". The shelter taps **Volunteer reached**.
9. The **Goods delivered** button appears. The volunteer taps it.
10. The screen asks for a 6-digit OTP. The shelter reads the OTP shown on its own device aloud, and the volunteer types it in.
11. A correct OTP marks the delivery **Completed** and shows a thank-you screen. **[proposed]** After 5 wrong attempts the delivery is flagged to Admin.

**FR-3.7** **[proposed]** The volunteer can cancel before **Goods received**, with a reason. The order then goes back to the current round (§8) and the warehouse is notified. After **Goods received**, the volunteer cannot cancel in the app and has to call the shelter or Admin.

**FR-3.8** **[proposed]** If the volunteer hasn't reached the warehouse within 3 hours of confirmation, the warehouse can mark them "No-show". The order goes back to the current round.

**FR-3.9** The volunteer can see a history of past deliveries.

---

## 4. Warehouse

### 4.1 Signup fields

Warehouse name, manager name, phone, password, and an address with a map-picked point. **[proposed]** Opening hours are a next-version feature.

### 4.2 Inventory

**FR-4.1** **Add item**:
- Category: a dropdown of Bedsheets, Blankets, Shirts, Pants, Sweaters, Others.
- If Others is picked, a required text box (≤ 50 characters) describes it.
- Size: a dropdown whose options depend on the category (FR-4.2).
- **[proposed]** Quantity: if N > 1, the system creates N items, each with its own ID, in one step.

**FR-4.2** **[proposed]** Sizes by category:

| Category | Sizes |
|---|---|
| Shirts, Pants, Sweaters | Kids S/M/L, Adult S/M/L/XL/XXL |
| Bedsheets, Blankets | Single, Double |
| Others | Free text (≤ 20 characters) |

**FR-4.3** For each item the system assigns a 6-character alphanumeric Item ID that is unique across the whole system. **[proposed]** Confusable characters (0/O, 1/I/L) are left out so the IDs are easy to chalk on and read back.

**FR-4.4** After adding items, the manager sees the new Item IDs in large type so they can write them on the goods. **[proposed]** The IDs can also be printed as a list.

**FR-4.5** Item states: **Available**, then **Reserved** (in an order), then **Handed over** (goods given), then **Delivered**. An item that goes back to inventory returns to Available.

**FR-4.6** The manager can view inventory filtered by category, size and state. Available items can be edited or deleted. Reserved items cannot.

### 4.3 Orders and deliveries

**FR-4.7** After each Agent-1 run (5 AM, 5 PM), the warehouse gets a "Pack these orders" notification. Each order is one box for one shelter, with its item ID list.

**FR-4.8** When a volunteer is confirmed for an order, the warehouse is notified with the volunteer's name, item ID list, live location, and a **Call volunteer** button.

**FR-4.9** The warehouse has a **Deliveries** list (orders waiting for a volunteer, confirmed, at the warehouse, handed over) and a detail screen for each delivery showing the shelter, items, volunteer, status and live location. The manager can go back and forth between the list and the detail screens.

**FR-4.10** On the detail screen:
- **Volunteer reached** is enabled only after the volunteer has tapped Reached warehouse.
- **Goods given** is enabled only after Volunteer reached.

**FR-4.11** When the volunteer taps **Goods received**, the order's items leave the warehouse's inventory and the delivery leaves its active list. **[proposed]** It stays readable under History.

---

## 5. Shelter

### 5.1 Signup fields

Shelter name, contact person, phone, password, address with a map-picked point. **[proposed]** Also the approximate number of people housed, which Agent-1 uses to weigh fairness.

### 5.2 Requests

**FR-5.1** A shelter raises a request made of line items. Each line has a category (same list as FR-4.1, with Others ≤ 50 characters), a size (same as FR-4.2) and a quantity.

**FR-5.2** Every request has a required **Instructions** box in natural language, explaining what is urgent and why (for example "2 sweaters are urgent, 2 people are sick from the cold"). **[proposed]** 500 characters max.

**FR-5.3** Request states: **Open**, **Partly fulfilled**, **Fulfilled**, **Cancelled**. Quantities still outstanding stay open for later Agent-1 runs.

**FR-5.4** **[proposed]** The shelter can edit or cancel the parts of a request that are not yet in an order.

### 5.3 Receiving

**FR-5.5** The shelter sees incoming deliveries with the volunteer's name, item list, live location and a **Call volunteer** button.

**FR-5.6** After the volunteer taps Reached shelter, the shelter's **Volunteer reached** button is enabled.

**FR-5.7** When the volunteer taps Goods delivered, the shelter's screen shows the 6-digit OTP for that delivery. It is generated per delivery and **[proposed]** stays valid for 30 minutes, with regeneration allowed.

**FR-5.8** **[proposed]** The shelter can report a problem with a completed delivery (missing or wrong items). The report goes to Admin.

---

## 6. Admin

All **[proposed]**:

**FR-6.1** Approve or reject Warehouse and Shelter signups.

**FR-6.2** View every user, request, order and delivery, with filters.

**FR-6.3** View each agent run: when it ran, its inputs, the orders it created, and the reasoning it gave (FR-7.4).

**FR-6.4** Trigger any agent manually. This is needed for the demo and for testing.

**FR-6.5** Handle flagged cases (OTP lockout, problem reports, no-shows) and cancel a delivery, which sends its items back to inventory.

**FR-6.6** Deactivate a user.

---

## 7. Agent-1: Allocation (5:00 AM and 5:00 PM)

**FR-7.0** Scope: Agent-1 only decides **which items go from which warehouse to which shelter**, and splits each warehouse → shelter allocation into orders (boxes). It does not pick volunteers. That is Agent-2/3's job.

**FR-7.1** Inputs:
- all open request quantities and their instructions text,
- all Available items with their warehouse,
- warehouse and shelter locations,
- volunteer supply around each warehouse: the count and carry capacities of volunteers whose Available toggle is on (FR-3.0) and who could reach that warehouse within the 15 km matching range (§8.1).

**FR-7.2** Output: one single, final allocation per run, which is a list of orders. Each order is one warehouse → one shelter, with specific Item IDs and an estimated weight. Items are moved to Reserved. There are no drafts or second passes visible to users.

**FR-7.3** Fairness rules (to agree on):
- Urgency comes from the instructions text and is scored by the AI. The most urgent needs are served first.
- **[proposed]** Spread items across shelters before fully serving one: no shelter gets a second unit of a line until every shelter with that line has one, unless urgency overrides.
- **Choosing between warehouses:** when the same item (category and size) is available at more than one warehouse, Agent-1 weighs the volunteer supply near each warehouse (FR-7.1) together with the distance to the shelter, and divides the quantity between warehouses accordingly. Stock sitting where no volunteer can carry it is not picked when other stock is reachable.
- **Weight-based splitting:** when an allocation's estimated weight (FR-7.3a) is more than the volunteers near that warehouse can carry in one trip, it is split into several orders, each within a capacity those volunteers actually have.
- **[proposed]** Size must match exactly. No substitutes in v1.

**FR-7.3a** Weight is never entered by anyone. Agent-1 estimates each item's weight from its category, size and, for Others, the description (for example an adult blanket ≈ 1.5 kg, a shirt ≈ 0.3 kg). It sums these into an estimated order weight, which is matched against volunteer carry capacity (FR-3.1) and shown on pings as "≈ X kg".

**FR-7.3b** Accuracy: before anything is saved, the system checks Agent-1's output and rejects it if any of these fail:
- every Item ID exists, belongs to the stated warehouse and is Available,
- no item is used twice,
- no shelter gets more of a line than it has open,
- every order is within the carry capacity of at least one available volunteer near its warehouse,
- every order has a reason.

On rejection, the agent is re-run with the list of errors. **[proposed]** After 3 rejections the run is marked failed, nothing is saved, and Admin is alerted.

**FR-7.4** For each order, Agent-1 stores a short human-readable reason (for example "Shelter B: 2 adult-M sweaters marked urgent (illness); nearest stock at Warehouse 3"). Admin sees it, and **[proposed]** the shelter does too.

**FR-7.5** Agent-1 finishes, notifies warehouses (FR-4.7), and stops.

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

**FR-8.5** After Round 4 (10–15 km), an order with no volunteer is cancelled. Its items go back to Available, its request quantities go back to Open, and the next day's Agent-1 run retries them. The warehouse and shelter are notified.

**FR-8.6** **[proposed]** Orders from the 5 PM allocation that are still unassigned at the end of the evening rounds are cancelled the same way. No pings are sent overnight (say 10 PM to 6 AM).

**FR-8.7** An order cancelled by a volunteer (FR-3.7) or marked as a no-show (FR-3.8) re-enters the band it was in.

> Note: only Agent-1 needs judgement from an AI. Agent-2 and Agent-3 are fixed rules (distance and filters), and they can be plain scheduled jobs.

---

## 9. Location and notifications

**FR-9.1** Distances: **[proposed]** straight-line distance for matching, and real routing only inside the maps app the volunteer opens.

**FR-9.2** Live volunteer tracking uses AWS Location Service. It runs only from confirmation until the delivery is Completed or cancelled, and never otherwise.

**FR-9.3** The 100 m geofence that unlocks "Reached warehouse" or "Reached shelter" is checked against the tracked position.

**FR-9.4** Notifications (**[proposed]** in-app plus web push, with SMS as a fallback for pings):
- Volunteer: ping, confirmed, not needed, delivery cancelled.
- Warehouse: pack these orders, volunteer confirmed, volunteer arriving, order cancelled.
- Shelter: order allocated, volunteer on the way, delivered, order cancelled.
- Admin: flags.

**FR-9.5** All times are IST.

---

## 10. Non-functional (v1)

- **[proposed]** A mobile-first web app (PWA), so the hackathon build is one codebase for all four roles.
- Phone numbers and live locations are shown only to the parties of an active delivery.
- Every state change is logged with who made it and when, so the delivery timeline can be audited.

---

## 11. Next version (out of scope for v1)

- Phone and email verification (OTP at signup)
- Voice input for shelter instructions
- Volunteer availability windows and time slots
- Warehouse opening hours
- Size substitution (for example L for M)
- Multiple orders per trip
- Ratings and feedback

---

## 12. Open questions

**Q2. One ID per physical item?** If 40 blankets arrive, does the manager chalk 40 IDs? An alternative is one ID per bundle of the same category and size, with a quantity.

**Q4. Ping window length** (proposed 30 min). With four rounds, an order allocated at 5 AM and pinged at 8 AM is settled by about 10 AM.

**Q5. Morning pack notification.** Agent-1 runs at 5 AM and 5 PM, but "everyday morning" was only mentioned for the warehouse. Does the warehouse get a pack notification after both runs?

**Q6. Admin scope.** Is the admin list in §6 what you want, or is the admin role lighter?
