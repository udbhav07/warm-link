# Warm Link: High-Level Design (v1)

Status: draft
Sources: [REQUIREMENTS.md](REQUIREMENTS.md) (FR numbers), [IMPLEMENTATION-PLAN.md](IMPLEMENTATION-PLAN.md) (plan §), [design doc](../designs/warm-link.md) (decisions and why).

This document is the one-page view of the system: what the parts are, how they talk, who can call what, and the targets v1 must meet. Detail lives in the plan; this file points to it instead of repeating it.

---

## 1. System context

```
  Volunteer ─┐                                        ┌─► Amazon Bedrock (Strands agents)
  Warehouse ─┼─► Capacitor app / web app ─► API ─► Backend ─┼─► Amazon Location Service (tracker)
  Shelter   ─┤        (one codebase)                  ├─► Open-Meteo (forecasts, FR-7.6)
  Admin     ─┘                                        └─► SNS → FCM (push)
```

- Four roles share one app and one login (FR-2.1, FR-2.2). Every role installs the Capacitor app for push; the plain web app is a fallback with in-app notifications only (FR-9.4).
- External dependencies: Bedrock (AI), Location Service (live tracking), Open-Meteo (weather), FCM through SNS (push), Cognito email (verification codes).

## 2. Architecture

```
                 ┌──────────── Cognito (users, custom:role, email codes) ─────────────┐
                 │                                                                     │
 Apps ──HTTPS──► API Gateway (HTTP API, JWT authorizer) ──► API Lambdas ──────────────► DynamoDB
                                    │                        │  login, profile,          Users, Bundles,
                                    │                        │  bundles, requests,        Requests, Orders,
                                    │                        │  orders, pings, admin      Pings, AgentRuns,
                                    │                        │                            Config, Notifications,
                                    │                        ├─► request reader ─► Bedrock    TripCounters,
                                    │                        ├─► weight estimator ─► Bedrock  AuditLog
                                    │                        └─► /location ─► Location tracker
                                    │
 EventBridge Scheduler ─┬─ 05:00/17:00 ─► island builder ─► SQS allocation ─► Agent-1 ×N ─► Bedrock
                        │                                        last instance ─► SQS round1 ─► Agent-2
                        ├─ every 3 h ─► cold-snap watcher ─► Open-Meteo
                        ├─ per round ─► Agent-3 (rounds 2–4)
                        ├─ 30 min + 04:30/04:50/16:30/16:50 ─► deadline sweeper
                        └─ 30 min ─► stuck-round sweep
 Agent-2 / Agent-3 ─► SQS pings ─┐
 state changes ─► EventBridge bus ─► SQS notifications ─┴─► notifier ─► SNS/FCM + Notifications table
```

| Component | Responsibility | Detail |
|---|---|---|
| API Lambdas | All user actions, each checked against role and ownership (§4) | plan §2.4 |
| Login Lambda | Phone or email login on the server; never returns the email | FR-2.4, plan §1 |
| Request reader | One Bedrock call per request: urgency and type preference per line | FR-5.2a |
| Weight estimator | One Bedrock call per bundle: weight of one piece | FR-4.1, FR-7.3a |
| Island builder | Splits each run into delivery islands before Agent-1 starts, takes the run lock | FR-7.0a, plan §2.1b |
| Agent-1 | Rank (code) → pick warehouses (AI) → validate → pack (code) → reasons (AI) → commit | FR-7, plan §2.1a |
| Agent-2 | Round 1 pings for one run's orders, started by the run's `round1` message; volunteers pre-filtered in code (availability off, daily trips used), per-round weight and distance allowances | FR-8.1, FR-8.2a, FR-8.2b |
| Agent-3 | Rounds 2–4 (larger allowances each round; Round 4 allows one trip over the daily limit), cancel after Round 4 or at quiet hours | FR-8.2a, FR-8.2b, FR-8.3 to FR-8.6 |
| Cold-snap watcher | Forecast check, district snap flags, extra runs | FR-7.6 |
| Deadline sweeper | Expires orders past their own pickup deadline | FR-3.8 |
| Notifier | Push and in-app notifications | FR-9.4 |

Agent-1 is the only component with AI judgement, and it never assigns volunteers: it outputs (warehouse, shelter) → items, split into orders. Agent-2 and Agent-3 are plain rules and the only ones that pick volunteers.

## 3. API

All endpoints except signup and login need a Cognito JWT. The server reads the role from `custom:role` and the user's `status` (`active` only, FR-2.6, FR-6.6) on every call. "Own" means the caller is a party to that record: the order's volunteer, warehouse or shelter.

### 3.1 Everyone

| Method and path | Purpose | FR |
|---|---|---|
| Cognito `SignUp` / `ConfirmSignUp` (from the app) | Sign up with a role, verify the email code | FR-2.2, FR-2.4a |
| `POST /login` | Phone or email plus password → tokens; one error for every failure | FR-2.4 |
| `GET /me`, `PATCH /me` | View and edit own profile | FR-2.7 |
| `POST /devices` | Register a push token | FR-9.4 |
| `GET /notifications` | In-app notifications | FR-9.4 |

### 3.2 Volunteer

| Method and path | Purpose | FR |
|---|---|---|
| `PATCH /me/availability` | Available toggle | FR-3.0 |
| `GET /pings` | Open pings (area only, no addresses) | FR-3.2, FR-3.6 |
| `POST /pings/{orderId}/accept` (body: pingId) | Accept; first accept wins, retries are idempotent | FR-3.4, Q7 |
| `POST /pings/{orderId}/dismiss` | Dismiss | FR-3.2 |
| `GET /me/orders`, `GET /me/history` | My orders, past deliveries | FR-3.4a, FR-3.9 |
| `POST /trips` (body: orderIds) | Start a trip, single or grouped | DF-1, FR-3.4b |
| `POST /location` | Position updates while a trip is active | DF-2, FR-9.2 |
| `POST /orders/{id}/reached-warehouse` (body: imHere?) | Reached warehouse, or "I'm here" | DF-3 |
| `POST /orders/{id}/goods-received` | Goods received | DF-5 |
| `POST /orders/{id}/reached-shelter` (body: imHere?) | Reached shelter, or "I'm here" | DF-7 |
| `POST /orders/{id}/goods-delivered` | Goods delivered; the shelter's OTP is generated | DF-9 |
| `POST /orders/{id}/otp` (body: code) | Enter the OTP | DF-10, DF-11 |
| `POST /orders/{id}/cancel` (body: reason) | Cancel before Goods given | FR-3.7 |

### 3.3 Warehouse

| Method and path | Purpose | FR |
|---|---|---|
| `POST /bundles`, `GET /bundles` | Add a bundle; inventory with filters and state counts | FR-4.1, FR-4.6 |
| `PATCH /bundles/{id}`, `DELETE /bundles/{id}` | Edit or delete, only when all pieces are Available | FR-4.6 |
| `GET /warehouse/orders`, `GET /orders/{id}` | Deliveries list and detail | FR-4.9 |
| `POST /orders/{id}/swap` (body: fromBundleId, toBundleId) | Atomic bundle swap | FR-4.7a |
| `POST /orders/{id}/volunteer-reached` | Volunteer reached the warehouse | FR-4.10 |
| `POST /orders/{id}/goods-given` | Goods given | FR-4.10, FR-4.11 |
| `POST /orders/{id}/goods-returned` | Goods back after an Unresolved cancel | FR-6.5 |
| `GET /orders/{id}/location` | Volunteer's live position while the trip is active | FR-4.8 |

### 3.4 Shelter

| Method and path | Purpose | FR |
|---|---|---|
| `POST /requests`, `GET /requests` | Raise a request; list own requests with their read-back | FR-5.1, FR-5.2a |
| `PATCH /requests/{id}` | Edit lines not yet in an order, correct the read-back | FR-5.4, FR-5.2a |
| `POST /requests/{id}/cancel` | Cancel lines not yet in an order | FR-5.4 |
| `GET /shelter/deliveries` | Incoming deliveries | FR-5.5 |
| `GET /orders/{id}/location` | Volunteer's live position while the trip is active | FR-5.5 |
| `POST /orders/{id}/volunteer-reached` | Volunteer reached the shelter | FR-5.6 |
| `GET /orders/{id}/otp`, `POST /orders/{id}/otp/regenerate` | Show the OTP; regenerate keeps the attempt count | FR-5.7 |
| `POST /orders/{id}/problem` | Report a problem with a completed delivery | FR-5.8 |

### 3.5 Admin

| Method and path | Purpose | FR |
|---|---|---|
| `GET /admin/users` | Users with filters | FR-6.2 |
| `POST /admin/users/{id}/approve`, `/reject`, `/deactivate`, `/promote` | Approvals, deactivation, make admin; the root admin is refused | FR-6.1, FR-6.6, FR-6.7 |
| `GET /admin/requests`, `GET /admin/orders` | All requests and orders | FR-6.2 |
| `GET /admin/runs`, `GET /admin/runs/{runId}` | Agent runs with inputs, orders and reasons | FR-6.3 |
| `POST /admin/agents/{agent}/run` | Run an agent now | FR-6.4 |
| `POST /admin/cold-snap` (body: district) | Simulate a cold snap | FR-7.6 |
| `GET /admin/flags` | Flagged cases | FR-6.5 |
| `POST /admin/orders/{id}/cancel`, `POST /admin/orders/{id}/mark-lost` | Cancel a delivery; mark Unresolved goods lost | FR-6.5 |

## 4. Access matrix

R = read, W = create or change, — = no access. "Own" = records the caller is a party to.

| Data | Volunteer | Warehouse | Shelter | Admin |
|---|---|---|---|---|
| Own profile | R W | R W | R W | R W |
| Other users | — | — | — | R W (not the root admin's role) |
| Bundles | — | own warehouse: R W | — | R |
| Requests | — | — | own: R W | R |
| Pings | own: R W | — | — | R |
| Order (area, weight, items) | pinged or own: R | own: R | own: R | R |
| Order addresses and phone numbers | own, after confirmation: R | own: R | own: R | R |
| Order status steps | own: W (volunteer steps) | own: W (warehouse steps) | own: W (shelter steps) | W (cancel, lost) |
| OTP code | — never | — | own: R | — |
| Live location | own: W | own order, trip active: R | own order, trip active: R | — |
| Agent runs, flags | — | — | — | R W |

Phone numbers and live locations go only to the parties of an active delivery (Requirements §10).

## 5. Main flows

### 5.1 Allocation to confirmed volunteer

```
Scheduler   IslandBuilder   Agent-1 (×N)        DynamoDB          Agent-2        Notifier    Volunteer
  │05:00 ──────►│ take lock    │                    │                 │              │            │
  │             │ build islands│                    │                 │              │            │
  │             │──SQS msg────►│ rank → AI picks → validate → pack → reasons            │            │
  │             │              │──save plan, commit orders (Reserved)─►│              │            │
  │             │              │ last instance: release lock ─SQS round1─►│ (waits to 06:00)         │
  │             │              │                    │◄─ eligible ─────│──SQS pings──►│──push─────►│
  │             │              │                    │◄────────── accept (conditional write) ───────│
  │             │              │                    │ confirmed ─────────────────────►│─"confirmed"►│
```

### 5.2 Delivery hand-over

```
Volunteer                 API                    Warehouse              Shelter
 Start trip ─────────────►│ trip_started                                 
 positions ──────────────►│ → Location tracker                           
 Reached warehouse (≤100 m or I'm here) ─►│ at_warehouse ──notify──►│                     
                          │◄────────────── Volunteer reached ─────────│                     
                          │◄────────────── Goods given (stock → Handed over)                 
 Goods received ─────────►│                                                                  
 Reached shelter (≤100 m or I'm here) ──►│ at_shelter ──────────────notify──────────►│     
                          │◄──────────────────────────────── Volunteer reached ────────│     
 Goods delivered ────────►│ OTP generated (hash stored) ─────────── code shown ───────►│     
 types code ─────────────►│ verify hash → completed (stock → Delivered)                       
```

### 5.3 When an order doesn't go through

```
awaiting_volunteer ── no one by Round 4, or quiet hours ──► unassigned  → stock Available, lines Open
confirmed … wh_volunteer_reached ── volunteer cancel ──► awaiting_volunteer (same round, new timer)
confirmed … trip_started ── past own deadline ──► expired → stock Available, lines Open
at_warehouse / wh_volunteer_reached ── past deadline + 30 min ──► expired
before goods_given ── Admin cancel ──► cancelled → stock Available
after goods_given ── Admin cancel ──► unresolved ──► returned (Goods returned) | lost (Mark lost)
awaiting_otp ── 5 wrong codes ──► otp_flagged → Admin
```

The full state list is in plan §2.4.

## 6. Data

Tables, keys and indexes are in plan §3. The rules that keep data correct:
- Every bundle's state counts (Available, Reserved, Handed over, Unresolved, Delivered, Lost) always add up to its total (FR-4.5).
- Every multi-item change is one DynamoDB transaction, with one update per item (plan §2.1a step 8).
- Each status step is a conditional update from the expected previous status, so steps can't be skipped or repeated (plan §2.4).
- Every state change writes an AuditLog record with who and when (Requirements §10).

## 7. Non-functional targets (v1)

**[proposed]** All numbers below are targets to agree on, sized for the hackathon demo and a first city.

| Area | Target |
|---|---|
| Scale | 1 city: up to 50 warehouses, 200 shelters, 2,000 volunteers, 5,000 bundles |
| Agent-1 run | Finishes within 10 minutes from the 05:00 or 17:00 trigger, every instance within the 15-minute Lambda limit |
| Pings | Sent within 1 minute of a round opening |
| API | p95 under 1 second, except login and Bedrock-backed saves (under 5 seconds) |
| Location | One position every 30 seconds while a trip is active; none otherwise (FR-9.2) |
| Availability | Best effort on managed services; no data loss on a Lambda retry (idempotent writes) |
| Security | Server-side role and ownership checks on every call (§4); OTP stored only as a hash; no AWS credentials on the phone |
| Privacy | Addresses and phone numbers only after confirmation; live location only during an active trip |
| Cost | Pay-per-use services only; Bedrock calls limited to the request reader, the weight estimator and Agent-1 |

## 8. Deployment

- **Backend:** AWS CDK (Python), one app. Two stacks: `dev` for building, and `demo`, frozen at the demo freeze (plan §4).
- **Web app:** S3 and CloudFront (or Amplify Hosting).
- **Mobile:** the Capacitor Android APK for every role, installed directly for the demo.
- **Configuration:** SSM Parameter Store under `/warmlink/<env>/` (plan §2.5).
- **Rollback:** redeploy the previous CDK version; DynamoDB data is kept.
