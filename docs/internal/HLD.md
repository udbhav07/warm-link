# Warm Link: High-Level Design (v1)

Status: draft
Sources: [REQUIREMENTS.md](REQUIREMENTS.md) (FR numbers), [IMPLEMENTATION-PLAN.md](IMPLEMENTATION-PLAN.md) (plan §), [design doc](../designs/warm-link.md) (decisions and why).

This document is the high-level view of the system: the modules, every Lambda and what triggers it, how data moves between them, who can call what, and the targets v1 must meet. Mechanics (keys, conditions, retries) live in the plan; this file points to them instead of repeating them.

---

## 1. System context

```mermaid
flowchart LR
    V["Volunteer"] --> APP
    W["Warehouse manager"] --> APP
    S["Shelter"] --> APP
    A["Admin"] --> APP
    APP["Warm Link app<br/>Capacitor + web, one codebase"] --> BE["Warm Link backend<br/>AWS serverless"]
    BE --> BR["Amazon Bedrock<br/>Strands agents"]
    BE --> LOC["Amazon Location Service<br/>live tracking"]
    BE --> OM["Open-Meteo<br/>forecasts"]
    BE --> PUSH["SNS to FCM<br/>push"]
    BE --> MAIL["Cognito email<br/>codes, temp passwords"]
```

- Four roles share one app and one login (FR-2.1, FR-2.2). Every role installs the Capacitor app for push; the plain web app is a fallback with in-app notifications only (FR-9.4).
- Only volunteers sign up publicly. Admins create Warehouse, Shelter and Admin accounts (FR-2.3, FR-6.1, FR-6.7).

## 2. Overall architecture

### 2.1 Diagram

Every Lambda carries its number from the inventory in §2.2. Solid arrows are calls or messages; dotted arrows are asynchronous invokes or manual triggers. DynamoDB and SSM edges are not drawn: every Lambda except L1 reads and writes DynamoDB, and every Lambda reads its settings from SSM.

Split in two so it stays readable: **2.1a** is what happens when someone uses the app, **2.1b** is everything that runs on a schedule or a queue. Both use the Lambda numbers from §2.2.

**2.1a Requests from the app**

```mermaid
flowchart LR
    subgraph CLIENT["Clients"]
        APP["Capacitor app<br/>all 4 roles"]
        WEB["Web app<br/>S3 + CloudFront"]
    end

    COG["Cognito user pool<br/>custom:role"]
    APIGW["API Gateway<br/>HTTP API, JWT authorizer"]

    subgraph TRIG["Cognito triggers"]
        L1["L1 pre-signup"]
        L2["L2 post-confirmation"]
    end

    subgraph API["API Lambdas"]
        L3["L3 login"]
        L4["L4 accounts"]
        L5["L5 volunteer"]
        L6["L6 warehouse"]
        L7["L7 shelter"]
        L8["L8 admin"]
        L9["L9 location"]
    end

    subgraph AIH["AI helpers"]
        L10["L10 request reader"]
        L11["L11 weight estimator"]
    end

    BR["Bedrock"]
    LOC["Location tracker"]
    DDB[("DynamoDB")]
    QX[["accepts FIFO"]]
    L21["L21 accept processor"]
    BUS(["EventBridge bus"])

    APP --> APIGW
    WEB --> APIGW
    APP -->|"volunteer signup"| COG
    COG --> L1
    COG --> L2
    APIGW --> L3 & L4 & L5 & L6 & L7 & L8 & L9
    L3 -->|"AdminInitiateAuth,<br/>new-password challenge"| COG
    L4 -->|"AdminCreateUser"| COG
    L7 -.->|"request saved"| L10
    L6 -.->|"bundle saved"| L11
    L10 --> BR
    L11 --> BR
    L9 --> LOC
    L5 -->|"accept, grouped by order"| QX --> L21
    L4 & L5 & L6 & L7 & L8 & L21 --> DDB
    L5 & L6 & L7 & L8 & L21 -->|"status changed"| BUS
```

**2.1b Scheduled and queued work**

```mermaid
flowchart TB
    SCH(["EventBridge Scheduler<br/>crons + one-off timers"])

    subgraph ALLOC["Allocation"]
        L12["L12 island builder"]
        QA[["allocation"]]
        L13["L13 Agent-1 x N"]
    end

    subgraph MATCH["Volunteer matching"]
        QR[["round1"]]
        L14["L14 Agent-2<br/>Round 1"]
        L15["L15 Agent-3<br/>Rounds 2 to 4"]
    end

    subgraph JOBS["Scheduled jobs"]
        L16["L16 cold-snap watcher"]
        L17["L17 deadline sweeper"]
        L18["L18 stuck-round sweep"]
        L20["L20 unconfirmed-user cleanup"]
    end

    subgraph NOTIFY["Notifications"]
        QP[["pings"]]
        BUS(["EventBridge bus"])
        QN[["notifications"]]
        L19["L19 notifier"]
    end

    L8["L8 admin"]
    L5["L5 volunteer"]
    BR["Bedrock"]
    OM["Open-Meteo"]
    SNS["SNS to FCM"]
    COG["Cognito"]

    SCH -->|"05:00 and 17:00"| L12
    L8 -.->|"run now"| L12
    L16 -->|"cold-snap extra run"| L12
    L12 -->|"1 message per instance"| QA --> L13
    L13 --> BR
    L13 -->|"last instance ends"| QR --> L14
    L14 -->|"Round 1 timer, or 06:00 re-send"| SCH
    SCH -->|"round timer fires"| L15
    SCH -->|"06:00 re-send"| QR
    L15 -->|"next round timer"| SCH
    L5 -->|"volunteer cancel: new timer"| SCH
    L14 & L15 --> QP

    SCH -->|"every 3 h"| L16
    L16 --> OM
    SCH -->|"every 30 min + 04:30, 04:50, 16:30, 16:50"| L17
    SCH -->|"every 30 min"| L18
    SCH -->|"daily"| L20
    L18 -.->|"missed timer"| L15
    L18 -->|"run never matched"| QR
    L20 --> COG

    L15 & L17 -->|"status changed"| BUS
    BUS --> QN
    QP --> L19
    QN --> L19
    L19 --> SNS
```

### 2.2 Lambda inventory

21 Lambda functions. Three call Bedrock (L10, L11, L13). L13 runs as N concurrent instances per run, one per batch of islands. The split of API routes into L3 to L9 is **[proposed]**: one Lambda per role area, so each has only the IAM rights its routes need.

| # | Lambda | Module | Triggered by | Writes to / calls | Bedrock |
|---|---|---|---|---|---|
| L1 | pre-signup | Accounts | Cognito, on public signup | Rejects any role except volunteer | no |
| L2 | post-confirmation | Accounts | Cognito, after the email code | Sets `custom:role` (volunteer, or admin for the root email), Users row, uniqueness items | no |
| L3 | login | Accounts | `POST /login`, `POST /login/new-password` | Cognito `AdminInitiateAuth`, and `AdminRespondToAuthChallenge` for an Admin-created user's first login; never returns the email | no |
| L4 | accounts | Accounts | `/me`, `/devices`, `/notifications`, `/admin/users` | Profile, push tokens, `AdminCreateUser` for Warehouse, Shelter and Admin | no |
| L5 | volunteer | Matching, Delivery | `/me/availability`, `/pings`, `/trips`, volunteer steps under `/orders/{id}/` | Accept into the `accepts` queue, accept status, delivery steps, cancel (new round timer), OTP check | no |
| L6 | warehouse | Inventory, Delivery | `/bundles`, `/warehouse/orders`, warehouse steps, swap | Bundles, async invoke of L11, Goods given, Goods returned | no |
| L7 | shelter | Requests, Delivery | `/requests`, `/shelter/deliveries`, shelter steps, OTP | Requests, async invoke of L10, OTP show and regenerate, problem reports | no |
| L8 | admin | Admin | `/admin/...` | Runs, flags, cancels, manual agent runs, simulated cold snap | no |
| L9 | location | Delivery | `POST /location`, `GET /orders/{id}/location` | Location tracker, only while a trip is active | no |
| L10 | request reader | Requests | Async invoke from L7 | Urgency and type preference per line; urgency 3 + Admin flag on failure | yes |
| L11 | weight estimator | Inventory | Async invoke from L6 | Weight of one piece; category middle + Admin flag on failure | yes |
| L12 | island builder | Allocation | Scheduler 05:00 and 17:00, L16, L8, lock-busy retry | Run lock, islands, `allocation` messages | no |
| L13 | Agent-1 instance | Allocation | `allocation` queue | Orders (Reserved stock), AgentRuns; last instance sends `round1` | yes |
| L14 | Agent-2 | Matching | `round1` queue | Round 1 pings, Round 1 timers, 06:00 re-send in quiet hours | no |
| L15 | Agent-3 | Matching | Round timer, L18 | Rounds 2 to 4, next timers, `unassigned` after Round 4 or quiet hours | no |
| L16 | cold-snap watcher | Cold snap | Scheduler every 3 h, L8 (simulate) | District snap flags, extra runs through L12 | no |
| L17 | deadline sweeper | Delivery | Scheduler every 30 min + 04:30, 04:50, 16:30, 16:50 | `expired` orders, stock back to Available | no |
| L18 | stuck-round sweep | Matching | Scheduler every 30 min | Fires L15 for missed timers, re-sends `round1` for runs never matched | no |
| L19 | notifier | Notifications | `pings` and `notifications` queues | SNS push, Notifications table | no |
| L20 | unconfirmed-user cleanup | Accounts | Scheduler daily | Deletes Cognito users unconfirmed after 24 h | no |
| L21 | accept processor | Matching | `accepts` FIFO queue, one order at a time | First accept wins (conditional write), trip counter, ping `won` or `lost` | no |

### 2.3 Messaging and schedules

| Channel | Type | Producer | Consumer |
|---|---|---|---|
| `allocation` | SQS | L12, one message per instance | L13 |
| `round1` | SQS | L13 (last instance), L18, 06:00 re-send | L14 |
| `accepts` | SQS FIFO, `MessageGroupId = orderId` | L5 | L21 |
| `pings` | SQS | L14, L15, volunteer-cancel re-queues | L19 |
| `notifications` | SQS | EventBridge bus rule | L19 |
| `delivery.status.changed` | EventBridge bus | L5, L6, L7, L8, L15, L17, L21 | `notifications` queue |
| Cron 05:00, 17:00 IST | Scheduler | | L12 |
| Cron every 3 h | Scheduler | | L16 |
| Cron every 30 min + 04:30, 04:50, 16:30, 16:50 | Scheduler | | L17 |
| Cron every 30 min | Scheduler | | L18 |
| Cron daily | Scheduler | | L20 |
| One-off round timer `orderId#round#attempt` | Scheduler | L14, L15, L5 | L15 |
| One-off 06:00 re-send | Scheduler | L14 | `round1` |
| One-off lock-busy retry, +10 min | Scheduler | L12 | L12 |

Every queue has a dead-letter queue after 3 failed attempts (plan §2.2).

## 3. Modules

| Module | What it owns | Lambdas | FR |
|---|---|---|---|
| Accounts | Signup, login, roles, profiles, admin-created accounts | L1, L2, L3, L4, L20 | FR-2 |
| Inventory | Bundles, piece weights, state counts | L6, L11 | FR-4 |
| Requests | Shelter requests, urgency read-back | L7, L10 | FR-5 |
| Allocation | Islands, Agent-1, run lock, orders with Reserved stock | L12, L13 | FR-7 |
| Matching | Volunteer filtering, Rounds 1 to 4, pings, accept queue | L14, L15, L18, L5, L21 | FR-3, FR-8 |
| Delivery | Trips, hand-over steps, tracking, OTP, deadlines | L5, L6, L7, L9, L17 | DF-1 to DF-11, FR-3.8, FR-9 |
| Cold snap | Weather check, urgency boost, extra runs | L16 | FR-7.6 |
| Notifications | Push and in-app | L19 | FR-9.4 |
| Admin | Oversight, manual triggers, flags, cancels | L8 | FR-6 |

### 3.1 Accounts

Public signup is for volunteers only. Warehouse, Shelter and Admin accounts are created by an Admin. The root admin email is fixed in code and becomes Admin when it verifies its code (FR-2.3).

```mermaid
sequenceDiagram
    autonumber
    actor Vol as Volunteer
    actor Adm as Admin
    participant App
    participant Cog as Cognito
    participant L1 as L1 pre-signup
    participant L2 as L2 post-confirmation
    participant L4 as L4 accounts
    participant L3 as L3 login
    participant DB as DynamoDB

    Note over Vol,DB: Volunteer signup, the only public signup
    Vol->>App: fill volunteer fields
    App->>Cog: SignUp
    Cog->>L1: pre-signup
    L1-->>Cog: allow volunteer only
    Cog-->>Vol: email code
    Vol->>App: enter code
    App->>Cog: ConfirmSignUp
    Cog->>L2: post-confirmation
    L2->>Cog: custom:role = volunteer, or admin for the root email
    L2->>DB: Users row + phone and email uniqueness items

    Note over Adm,DB: Warehouse, Shelter or Admin account
    Adm->>App: enter role and account fields
    App->>L4: POST /admin/users
    L4->>Cog: AdminCreateUser with custom:role
    L4->>DB: Users row + uniqueness items
    Cog-->>Adm: temporary password emailed to the new user

    Note over Vol,DB: Login, any role
    Vol->>App: phone or email + password
    App->>L3: POST /login
    L3->>DB: resolve phone to user
    L3->>Cog: AdminInitiateAuth
    alt Admin-created account, first login
        L3-->>App: new-password challenge session (no tokens)
        App->>L3: POST /login/new-password
        L3->>Cog: AdminRespondToAuthChallenge
    end
    L3-->>App: tokens only, same error for every failure
```

### 3.2 Inventory and requests

**[proposed]** Both AI helpers are invoked asynchronously after the save, so the user never waits on Bedrock; the read-back appears a few seconds later. A failure stores a safe default and flags Admin.

```mermaid
sequenceDiagram
    autonumber
    actor WH as Warehouse
    actor SH as Shelter
    participant L6 as L6 warehouse
    participant L11 as L11 weight estimator
    participant L7 as L7 shelter
    participant L10 as L10 request reader
    participant BR as Bedrock
    participant DB as DynamoDB

    WH->>L6: POST /bundles
    L6->>DB: bundle, all pieces Available
    L6-)L11: async invoke
    L11->>BR: estimate weight of one piece
    alt usable answer
        L11->>DB: store piece weight
    else error or bad output
        L11->>DB: category middle weight + Admin flag
    end

    SH->>L7: POST /requests with lines + instructions
    L7->>DB: request, lines Open
    L7-)L10: async invoke
    L10->>BR: read instructions
    alt usable answer
        L10->>DB: urgency 1 to 5 + type preference per line
    else error or bad output
        L10->>DB: urgency 3, no preference + Admin flag
    end
    SH->>L7: GET /requests shows the read-back, shelter can correct it
```

### 3.3 Allocation (island builder and Agent-1)

Partitioning finishes before Agent-1 starts. Agent-1 decides only (warehouse, shelter) to items, split into orders; it never assigns volunteers (FR-7.0).

```mermaid
flowchart TD
    T["Trigger: 05:00 / 17:00, cold snap, or run now"] --> LOCK{"L12 takes run lock?"}
    LOCK -->|"held by another run"| RETRY["One-off schedule: retry in 10 min"]
    RETRY --> LOCK
    LOCK -->|"taken"| G["Build graph: shelter and warehouse linked<br/>when matching stock and volunteer supply"]
    G --> CC["Connected components = islands"]
    CC --> BIG{"Island over 40 shelters?"}
    BIG -->|"yes"| LV["Louvain split, fixed seed<br/>cut pairs logged"]
    BIG -->|"no"| BATCH["Batch islands into instances<br/>first-fit-decreasing, up to 40 shelters"]
    LV --> BATCH
    BATCH --> Q[["allocation queue: 1 message per instance"]]
    Q --> P1

    subgraph INST["L13 Agent-1 instance"]
        P1["Pre-compute in code"] --> P2["Rank needs in code<br/>Pass A min share, Pass B priority"]
        P2 --> P3["AI picks warehouses<br/>Strands on Bedrock"]
        P3 --> P4{"Pick validator"}
        P4 -->|"errors, under 3 tries"| P3
        P4 -->|"3rd rejection"| FB["Use rank defaults<br/>ai_fallback + Admin flag"]
        P4 -->|"valid"| P5["Pack boxes in code<br/>up to pair median capacity"]
        FB --> P5
        P5 --> P6["AI writes reasons<br/>template on failure"]
        P6 --> P7["Full FR-7.3b check"]
        P7 --> P8["Resumable commit: one transaction per order<br/>Available to Reserved"]
    end

    P8 --> LAST{"Last instance of the run?"}
    LAST -->|"no"| END1["Done"]
    LAST -->|"yes"| REL["Release lock, send runId to round1"]
```

### 3.4 Matching (Agent-2 and Agent-3)

Agent-2 runs Round 1 right after each Agent-1 run. Agent-3 runs Rounds 2 to 4 off round timers. Both are plain code, and both get a volunteer list that code has already filtered (FR-8.2b).

| Round | Agent | Band (stay to warehouse) | Weight allowance | Distance allowance | Daily trips |
|---|---|---|---|---|---|
| 1 | Agent-2 | 0 to 5 km | +3% | +10% | up to trips per day |
| 2 | Agent-3 | 4 to 8 km | +10% | +10% | up to trips per day |
| 3 | Agent-3 | 7 to 12 km | +15% | +15% | up to trips per day |
| 4 | Agent-3 | 11 to 15 km | +20% | +15% | one extra allowed |

```mermaid
flowchart TD
    IN1[["round1 message: runId"]] --> QH{"Quiet hours<br/>10 PM to 6 AM?"}
    QH -->|"yes"| HOLD["One-off schedule:<br/>re-send at 06:00"]
    QH -->|"no"| R1["Agent-2: that run's orders not yet in Round 1"]
    TMR(["Round timer fires, or stuck-round sweep"]) --> R234["Agent-3: order still awaiting_volunteer<br/>conditional advance to next round"]
    R234 --> PAST{"After Round 4, or<br/>round would pass 10 PM?"}
    PAST -->|"yes"| UN["unassigned: stock Available, lines Open"]
    PAST -->|"no"| F
    R1 --> F

    subgraph FILTER["Code filter"]
        F["Remove volunteers with Available off"] --> F2["Remove volunteers with no trips left<br/>Round 4: one extra trip allowed"]
        F2 --> F3["Keep: in the round's band, within own limits<br/>+ round's weight and distance allowance,<br/>never pinged for this order"]
    end

    F3 --> SORT["Order: within own limits first, nearest first,<br/>then smallest overage; cap 10"]
    SORT --> ANY{"Anyone eligible?"}
    ANY -->|"no"| R234
    ANY -->|"yes"| PING[["pings queue"]]
    PING --> TIMER["Create round timer<br/>orderId#round#attempt"]
    PING --> ACC{"Volunteer accepts?"}
    ACC -->|"accepts queue, first accept wins"| CONF["confirmed"]
    ACC -->|"15 min, no winner"| TMR
```

**Accept and the loading screen.** A ping lives on the phone for 15 minutes. Accepts for the same order go through a FIFO queue grouped by order, so they are handled one at a time and one order can never go to two volunteers.

```mermaid
sequenceDiagram
    autonumber
    actor V1 as Volunteer A
    actor V2 as Volunteer B
    participant L5 as L5 volunteer
    participant QX as accepts FIFO queue
    participant L21 as L21 accept processor
    participant DB as DynamoDB

    V1->>L5: Accept, ping under 15 min old
    L5->>QX: enqueue, group = orderId, dedup = pingId
    L5-->>V1: loading screen, Waiting for confirmation
    V2->>L5: Accept the same order
    L5->>QX: enqueue behind A
    L5-->>V2: loading screen, Waiting for confirmation
    QX->>L21: A's accept
    L21->>DB: set volunteerId if empty + trip counter
    L21->>DB: ping A = won
    QX->>L21: B's accept
    L21->>DB: volunteerId already set
    L21->>DB: ping B = lost
    loop every 2 s while loading
        V1->>L5: GET /pings/{orderId}/status
        V2->>L5: GET /pings/{orderId}/status
    end
    L5-->>V1: Confirmed
    L5-->>V2: Another volunteer has taken this order, thanks
```

### 3.5 Delivery

```mermaid
sequenceDiagram
    autonumber
    actor Vol as Volunteer
    participant L5 as L5 volunteer
    participant L9 as L9 location
    participant LOC as Location tracker
    actor WH as Warehouse
    actor SH as Shelter

    Vol->>L5: Start trip, one order or a group
    loop while the trip is active
        Vol->>L9: POST /location
        L9->>LOC: BatchUpdateDevicePosition
    end
    Vol->>L5: Reached warehouse, 100 m check or I'm here
    L5-->>WH: notify
    WH->>L5: Volunteer reached
    WH->>L5: Goods given, stock to Handed over
    Vol->>L5: Goods received
    Vol->>L5: Reached shelter, 100 m check or I'm here
    L5-->>SH: notify
    SH->>L5: Volunteer reached
    Vol->>L5: Goods delivered
    L5->>L5: OTP generated, only the hash stored
    SH-->>Vol: reads the code shown on the shelter device
    Vol->>L5: enter OTP
    alt correct
        L5-->>Vol: completed, stock to Delivered
    else 5 wrong codes
        L5-->>SH: otp_flagged, sent to Admin
    end
```

Warehouse and shelter steps go through L6 and L7; the diagram shows them against L5 for brevity. Warehouse and shelter read the live position through `GET /orders/{id}/location` (L9) only while the trip is active.

### 3.6 Order lifecycle

```mermaid
stateDiagram-v2
    [*] --> awaiting_volunteer: Agent-1 commit
    awaiting_volunteer --> confirmed: first accept wins
    awaiting_volunteer --> unassigned: no one by Round 4, or quiet hours
    confirmed --> trip_started
    trip_started --> at_warehouse
    at_warehouse --> wh_volunteer_reached
    wh_volunteer_reached --> goods_given
    goods_given --> goods_received
    goods_received --> at_shelter
    at_shelter --> shelter_volunteer_reached
    shelter_volunteer_reached --> awaiting_otp
    awaiting_otp --> completed: correct OTP
    awaiting_otp --> otp_flagged: 5 wrong codes

    confirmed --> awaiting_volunteer: volunteer cancel, same round
    trip_started --> awaiting_volunteer: volunteer cancel
    confirmed --> expired: past own deadline
    trip_started --> expired: past own deadline
    at_warehouse --> expired: deadline + 30 min
    wh_volunteer_reached --> expired: deadline + 30 min
    confirmed --> cancelled: Admin cancel before goods_given
    goods_given --> unresolved: Admin cancel after goods_given
    goods_received --> unresolved: Admin cancel
    unresolved --> returned: Goods returned
    unresolved --> lost: Mark lost

    unassigned --> [*]
    expired --> [*]
    cancelled --> [*]
    returned --> [*]
    lost --> [*]
    completed --> [*]
```

A volunteer or Admin cancel is allowed from any status before `goods_given`; the diagram shows the main ones. Every exit that returns stock sends quantities back to Available and request lines back to Open, so the next Agent-1 run picks them up. The full list is in plan §2.4.

### 3.7 Cold snap

```mermaid
flowchart TD
    S(["Every 3 h, or Admin simulate"]) --> W["L16 reads Open-Meteo<br/>forecast min + past 7 days"]
    W -->|"Open-Meteo fails"| FL["Admin flag"]
    W --> C{"min 4 C or lower, or<br/>10 C or lower and 4.5 C below 7-day average?"}
    C -->|"no"| CLR["Clear district snap, re-arm if capped"]
    C -->|"yes"| ACT["District snap active, max 48 h<br/>Blankets and Sweaters lines get urgency +2"]
    ACT --> WIN{"6 AM to 1 PM, 4 h before next run and 10 PM,<br/>last cold-snap run over 12 h ago?"}
    WIN -->|"no"| NEXT["Boost applies at the next scheduled run"]
    WIN -->|"yes"| RUN["Extra run via L12<br/>only islands with that district's shelters"]
    RUN --> AG2["Agent-2 starts when the run ends"]
```

### 3.8 Notifications

```mermaid
flowchart LR
    A2["L14 Agent-2"] --> QP[["pings"]]
    A3["L15 Agent-3"] --> QP
    CAN["L5 volunteer cancel re-queue"] --> QP
    API["L5, L6, L7, L8, L15, L17, L21<br/>status changes"] --> BUS(["EventBridge bus"])
    BUS --> QN[["notifications"]]
    QP --> N["L19 notifier"]
    QN --> N
    N --> SNS["SNS to FCM<br/>Capacitor app push"]
    N --> NT[("Notifications table")]
    NT --> WEBF["Web fallback polls every 30 s"]
```

## 4. Data

Tables, keys and indexes are in plan §3. How they relate:

```mermaid
erDiagram
    USERS ||--o{ BUNDLES : "warehouse owns"
    USERS ||--o{ REQUESTS : "shelter raises"
    AGENTRUNS ||--o{ ORDERS : "creates"
    USERS ||--o{ ORDERS : "party to"
    BUNDLES ||--o{ ORDERS : "lines draw from"
    REQUESTS ||--o{ ORDERS : "lines fill"
    ORDERS ||--o{ PINGS : "offered as"
    USERS ||--o{ PINGS : "volunteer receives"
    USERS ||--o{ TRIPCOUNTERS : "per IST day"
    USERS ||--o{ NOTIFICATIONS : "receives"
    ORDERS ||--o{ AUDITLOG : "status history"
    CONFIG ||--o{ AGENTRUNS : "run lock"
```

Rules that keep data correct:
- Every bundle's state counts (Available, Reserved, Handed over, Unresolved, Delivered, Lost) always add up to its total (FR-4.5).
- Every multi-item change is one DynamoDB transaction, with one update per item (plan §2.1a step 8).
- Each status step is a conditional update from the expected previous status, so steps can't be skipped or repeated (plan §2.4).
- Every state change writes an AuditLog record with who and when (Requirements §10).

## 5. API

All endpoints except volunteer signup and login need a Cognito JWT. The server reads the role from `custom:role` and the user's `status` (`active` only, FR-2.6, FR-6.6) on every call. "Own" means the caller is a party to that record: the order's volunteer, warehouse or shelter.

### 5.1 Everyone (L3, L4)

| Method and path | Purpose | FR |
|---|---|---|
| Cognito `SignUp` / `ConfirmSignUp` (from the app) | Volunteer signup only, verify the email code | FR-2.2, FR-2.4a |
| `POST /login` | Phone or email plus password to tokens (an Admin-created user's first login gets a new-password challenge instead); one error for every failure | FR-2.4 |
| `POST /login/new-password` | Set own password at first login, then tokens | FR-2.4a |
| `GET /me`, `PATCH /me` | View and edit own profile | FR-2.7 |
| `POST /devices` | Register a push token | FR-9.4 |
| `GET /notifications` | In-app notifications | FR-9.4 |

### 5.2 Volunteer (L5, L9)

| Method and path | Purpose | FR |
|---|---|---|
| `PATCH /me/availability` | Available toggle | FR-3.0 |
| `GET /pings` | Open pings (area only, no addresses) | FR-3.2, FR-3.6 |
| `POST /pings/{orderId}/accept` (body: pingId) | Accept: queued, returns at once; retries are idempotent | FR-3.4, Q7 |
| `GET /pings/{orderId}/status` | Polled during the loading screen: `pending`, `won` or `lost` | FR-3.4 |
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

### 5.3 Warehouse (L6, L9)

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

### 5.4 Shelter (L7, L9)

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

### 5.5 Admin (L4, L8)

| Method and path | Purpose | FR |
|---|---|---|
| `GET /admin/users` | Users with filters | FR-6.2 |
| `POST /admin/users` (body: role, fields) | Create a Warehouse, Shelter or Admin account | FR-6.1, FR-6.7 |
| `POST /admin/users/{id}/deactivate` | Deactivate a user; the root admin is refused | FR-6.6 |
| `GET /admin/requests`, `GET /admin/orders` | All requests and orders | FR-6.2 |
| `GET /admin/runs`, `GET /admin/runs/{runId}` | Agent runs with inputs, orders and reasons | FR-6.3 |
| `POST /admin/agents/{agent}/run` | Run an agent now | FR-6.4 |
| `POST /admin/cold-snap` (body: district) | Simulate a cold snap | FR-7.6 |
| `GET /admin/flags` | Flagged cases | FR-6.5 |
| `POST /admin/orders/{id}/cancel`, `POST /admin/orders/{id}/mark-lost` | Cancel a delivery; mark Unresolved goods lost | FR-6.5 |

## 6. Access matrix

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

## 7. Non-functional targets (v1)

**[proposed]** All numbers below are targets to agree on, sized for the hackathon demo and a first city.

| Area | Target |
|---|---|
| Scale | 1 city: up to 50 warehouses, 200 shelters, 2,000 volunteers, 5,000 bundles |
| Agent-1 run | Finishes within 10 minutes from the 05:00 or 17:00 trigger, every instance within the 15-minute Lambda limit |
| Pings | Sent within 1 minute of a round opening |
| API | p95 under 1 second, except login (under 5 seconds) |
| Location | One position every 30 seconds while a trip is active; none otherwise (FR-9.2) |
| Availability | Best effort on managed services; no data loss on a Lambda retry (idempotent writes) |
| Security | Server-side role and ownership checks on every call (§6); OTP stored only as a hash; no AWS credentials on the phone |
| Privacy | Addresses and phone numbers only after confirmation; live location only during an active trip |
| Cost | Pay-per-use services only; Bedrock calls limited to L10, L11 and L13 |

## 8. Deployment

```mermaid
flowchart LR
    CDK["AWS CDK app, Python"] --> DEV["dev stack<br/>for building"]
    CDK --> DEMO["demo stack<br/>frozen at the demo freeze"]
    DEV --> RES["Cognito, API Gateway, 21 Lambdas,<br/>5 SQS + DLQs, Scheduler, bus,<br/>10 DynamoDB tables, tracker, SNS"]
    DEMO --> RES
    SSMP[("SSM /warmlink/env/")] --> RES
    FE["Web build"] --> S3["S3 + CloudFront"]
    FE --> CAP["Capacitor Android APK<br/>all roles"]
```

- **Backend:** AWS CDK (Python), one app, two stacks: `dev` for building and `demo`, frozen at the demo freeze (plan §4).
- **Web app:** S3 and CloudFront (or Amplify Hosting).
- **Mobile:** the Capacitor Android APK for every role, installed directly for the demo.
- **Configuration:** SSM Parameter Store under `/warmlink/<env>/` (plan §2.5).
- **Rollback:** redeploy the previous CDK version; DynamoDB data is kept.
