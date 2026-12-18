# Warm Link: Implementation Plan (v1)

Status: draft
Requirements: [REQUIREMENTS.md](REQUIREMENTS.md). FR numbers below refer to that document.

Team: 2 to 4 people. Hackathon: 24 to 48 hours. Infrastructure as code: **AWS CDK** (Python).

## 1. AWS stack

| Need | Service |
|---|---|
| Business logic and API handlers | **AWS Lambda** |
| AI agents | **Amazon Bedrock** models run through the **Strands Agents** SDK, inside Lambda |
| Queues between steps | **Amazon SQS** |
| Schedules and event routing | **Amazon EventBridge** (Scheduler for crons and one-off timers, plus event bus rules) |
| Database | **Amazon DynamoDB** |
| Live tracking | **Amazon Location Service** (trackers) |
| Weather for cold snaps (FR-7.6) | **Open-Meteo** forecast API (free, no key), with an admin "simulate cold snap" trigger for the demo |
| Graph work for islands (FR-7.0a) | **networkx** (pure Python, packed in a Lambda layer) |

Also needed, though not yet named (to confirm):
- **API Gateway** (HTTP API) in front of the Lambdas.
- **Cognito** for the shared login, with a `custom:role` attribute the app client cannot write. The signup form sends the chosen role as validation data. A pre-signup trigger rejects anything except volunteer, warehouse or shelter, and a post-confirmation trigger writes `custom:role` with admin credentials, so nobody can sign up as admin (FR-2.3). The root admin email (FR-2.3) is a constant in the shared backend code: post-confirmation gives that verified email `custom:role = admin`, and the deactivate and change-role endpoints refuse it. An admin-only endpoint promotes another active user to admin (FR-6.7) by setting `custom:role` with AdminUpdateUserAttributes and the Users row role in the same call; the user gets the new role at their next token refresh. A phone login is looked up to the account's email through the Users phone GSI first, because Cognito allows phone sign-in only for verified phones (v2). Its built-in email verification code covers FR-2.4a with no extra service. For the hackathon, Cognito's default email sender is enough (limited to about 50 emails a day). Before real use, switch Cognito to send through **SES** (one setting), after requesting SES production access, because SES starts in a sandbox that only sends to verified addresses.
- **SNS** for push (Android through FCM). Push reaches only the Capacitor app, so warehouse and shelter users on the plain web app poll for in-app notifications every 30 s. SMS to Indian numbers needs DLT sender and template registration (TRAI rules), which can take longer than the hackathon, so v1 is push and in-app only, and SMS waits for DLT approval.
- **S3 + CloudFront** (or Amplify Hosting) to serve the web app.

Client: one web app for all roles, wrapped with **Capacitor** for the mobile builds. Volunteers need background location (FR-9.2), which a browser PWA can't do once the screen locks. `@capacitor-community/background-geolocation` covers that (an Android foreground service, and "Always" permission on iOS). We may convert to a native app in the next version if needed.

## 2. Components

### 2.1 Agents

| Agent | Trigger | What runs |
|---|---|---|
| Agent-1, allocation (FR-7) | EventBridge Scheduler cron at 05:00 and 17:00 IST, and cold-snap triggers (FR-7.6) | An island-builder Lambda builds the delivery islands (2.1b) and puts one message per instance on the `allocation` SQS queue. Each message starts one Agent-1 Lambda running a Strands agent on Bedrock. See 2.1a. |
| Request reader (FR-5.2a) | Request submitted or edited (API) | A Lambda that makes one Bedrock call to turn the instructions into urgency (1 to 5) and a type preference per line, and stores them on the request. |
| Weight estimator (FR-4.1, FR-7.3a) | Bundle saved (API) | A Lambda that makes one Bedrock call to estimate the weight of one piece, and stores it on the bundle. |
| Cold-snap watcher (FR-7.6) | EventBridge Scheduler every 3 h | A Lambda that reads Open-Meteo forecast and past-7-day minimums for each district with shelters and applies the FR-7.6 rule. On a cold snap, it marks the district active, with a start time. It clears the mark when neither condition holds or after 48 h. Agent-1 adds the +2 boost when it reads lines from active districts. An extra Agent-1 run (then Agent-2) starts only from 6 AM, only if at least 4 h remain before both the next scheduled run and 10 PM, and only if the district's last cold-snap run was over 12 h ago. A snap ended by the 48 h cap stays off until a check where neither condition holds. |
| Pickup deadline sweeper (FR-3.8) | EventBridge Scheduler at 04:30 and 16:30 IST | A Lambda that cancels confirmed orders not yet at Goods given and returns their quantities to Available and their lines to Open. |
| Stuck-round sweep (FR-8.3) | EventBridge Scheduler every 30 min | A Lambda that fires Agent-3 for any order whose round window closed over 5 minutes ago without its timer firing. Outside quiet hours it also puts a `round1` message for any run whose `awaiting_volunteer` orders still have no round 10 minutes after the run ended (for example, its message went to the DLQ). |
| Agent-2, Round 1 matching (FR-8.1) | A `{runId}` message on the `round1` SQS queue, sent when that Agent-1 run ends (see Run lock below) | A Lambda that, for that run's orders not yet in Round 1, finds eligible volunteers within 0–5 km and puts one message per ping on the `pings` SQS queue. If the message arrives in quiet hours (FR-8.6, for example after the 5 AM run), it creates a one-off EventBridge schedule that re-sends it at 06:00 and stops. Because each message names its own run, a cold-snap run never hides the orders of an earlier run. |
| Agent-3, Rounds 2–4 (FR-8.3) | A one-off EventBridge Scheduler timer created when each round opens, firing when the ping window closes | A Lambda that, for each order still unassigned, either moves it to the next band and queues the pings, or cancels it after Round 4 (FR-8.5) or at quiet hours (FR-8.6). |

### 2.1a Agent-1 pipeline (one accurate output, FR-7.2, FR-7.3, FR-7.3b)

1. **Pre-compute in code for one instance:** open request lines with their stored urgency and preference, merged bundles with stored piece weights, the warehouse → shelter distance matrix, and volunteer supply per pair (count, capacities, median). Only volunteers with `available = true` are read. The model never does arithmetic on distances.
2. **Rank (code):** the FR-7.3 step 1 priority loop gives an ordered list of (shelter, line, qty).
3. **Pick warehouses (Strands agent on Bedrock):** for each ranked line, the agent gets the candidate warehouses with distance, stock, supply and reference cost. Rank's own warehouse assignment comes as the default, with the stock each warehouse has left after the other lines' defaults. The agent returns `{line, picks: [{warehouseId, qty, why}]}` through Strands structured output.
4. **A pick validator in code** checks the picks: stock not exceeded in total, the pair has supply, and quantities are at or below the ranked line (a short pick is fine, and the rest stays Open). On failure, it feeds the errors back to the agent, up to 3 tries.
5. **Pack (code):** first-fit-decreasing into boxes of at most the pair's median capacity (FR-7.3 step 3). Merged bundle rows are then expanded back to Bundle IDs, taking the bundles with the most Available pieces first (FR-7.1). The same helper is used to batch islands in 2.1b.
6. **Reasons (Strands agent):** one short reason per order, from the decision trace. If the call fails or skips an order, a template reason is built from the trace instead (FR-7.4). A missing reason never fails the run.
7. **Full FR-7.3b check** on the finished orders. Packing and weight failures are code bugs, so they fail the run and are never retried through the AI.
8. **Resumable commit:** the validated output is first saved on the `AgentRuns` row with status `committing`. Each order is then written in its own `TransactWriteItems`, which creates the order and moves its quantities from Available to Reserved together. Each update is conditioned on `availableCount >= qty` for the bundle and `openQty >= qty` for the request line. If a condition fails, that order is skipped, the run is marked `partial`, and the pieces stay Open (FR-7.3c). Each transaction is capped at 100 items, so there is one order per transaction. Order IDs are fixed (`runId#n`) and created only if absent, so if the Lambda dies partway, a retry finishes the same saved plan and skips the orders already written. The run is marked `committed` at the end. Without this, a crash after some of the orders would leave half a run saved, and a fresh re-run would allocate on top of it.

**Run lock (FR-7.3c):** the island builder takes the lock once per run, before it fans out: a lock row (`Config` table, `pk = agent1#lock`) holding the runId, written with a conditional put and a 15-minute expiry. Instance Lambdas of the same run never touch the lock. The run's `AgentRuns` row keeps a count of instances still running. Each instance decrements it when it ends (committed, partial or failed), and the one that brings it to 0 releases the lock and puts `{runId}` on the `round1` queue (even for a partial run; a failed run has no orders, so Agent-2 finds nothing). A run that finds the lock held by another runId (for example, a cold snap during the 5 AM run) is retried 10 minutes later through a one-off EventBridge schedule. A retried cold-snap run checks the FR-7.6 time window again first.

### 2.1b Island builder (FR-7.0a)

1. Build a graph: one node per shelter with open lines and per warehouse with matching stock, and an edge for each pair with volunteer supply of at least 1.
2. `networkx.connected_components` gives the islands. Splitting here is exact, because no goods can cross between components.
3. An island over 40 shelters is split with `networkx.community.louvain_communities` (fixed `seed`, so reruns give the same split). Edges cut by the split are logged on the AgentRuns row.
4. Islands are batched into instances with first-fit-decreasing, up to 40 shelters per instance.

Agent-2 and Agent-3 are distance and filter rules, so they are plain Lambdas and don't call Bedrock. That keeps them fast, cheap and predictable. They can become Strands agents later if needed.

The round timer uses EventBridge Scheduler rather than SQS delay because SQS delays max out at 15 minutes and the ping window is 30 minutes (FR-3.3).

Every agent can also be started manually through an admin API endpoint (FR-6.4), which invokes the same Lambda.

### 2.2 Queues (SQS)

| Queue | Producer | Consumer |
|---|---|---|
| `allocation` | Island builder (one message per instance, 2.1b) | The Agent-1 Lambda |
| `round1` | The last Agent-1 instance of a run, the stuck-round sweep, and the 06:00 quiet-hours re-send | The Agent-2 Lambda |
| `pings` | Agent-2, Agent-3, re-queues (FR-3.7) | The notifier Lambda, which sends push (SMS is v2) |
| `notifications` | Any state change (FR-9.4) | The notifier Lambda |

Each queue has a dead-letter queue, and messages land there after 3 failed attempts.

### 2.3 Events (EventBridge)

- Delivery state changes are published on the bus as `delivery.status.changed` and fan out to the notifications queue.

### 2.4 Key mechanics

- **First accept wins (FR-3.4):** a DynamoDB conditional write sets `volunteerId` on the order only if it is still empty. Later accepts fail the condition and get the "Another volunteer has taken this order" message. The Accept carries the ping ID, so a retried Accept from the winner sees its own volunteerId already set and returns "confirmed" (Q7). An Accept is also refused if the volunteer's `available` flag is off (FR-3.0) or their account isn't active. The same transaction increments a per-volunteer, per-day trip counter only if it is below their trips per day, and checks the order weight against their carry capacity (FR-3.1), so a volunteer pinged for several orders can't accept past their limit.
- **Ping expiry (FR-3.3):** checked from `sentAt` when an Accept arrives. TTL only cleans up old rows later, and can run hours late.
- **Trip grouping (FR-3.4b):** the API checks the distance and total-weight rules when the volunteer starts a grouped trip.
- **Delivery steps (DF-1 to DF-11):** each button is an API call that does a conditional update from the expected previous status, so steps can't be skipped or run twice.
- **Order statuses:** `awaiting_volunteer` (with round 1 to 4) → `confirmed` → `trip_started` → `at_warehouse` → `wh_volunteer_reached` → `goods_given` → `goods_received` → `at_shelter` → `shelter_volunteer_reached` → `awaiting_otp` → `completed`. Side exits: a volunteer cancel before `goods_given` returns to `awaiting_volunteer` in the same round (FR-3.7, FR-8.7). The deadline sweeper moves anything before `goods_given` to `expired` and returns the stock (FR-3.8). No volunteer after Round 4, or quiet hours, gives `unassigned` and returns the stock (FR-8.5, FR-8.6). Five wrong OTPs set `otp_flagged` (DF-11).
- **Reached check (FR-9.3):** on Reached warehouse or Reached shelter, the API reads the volunteer's last position from the tracker and accepts the tap only within 100 m.
- **OTP (FR-5.7):** generated when the volunteer taps Goods delivered and stored on the order with an expiry and an attempt counter.
- **Tracking (FR-9.2):** the app posts positions to a `/location` API Lambda, which calls `BatchUpdateDevicePosition` on the tracker, only from Start trip until the delivery ends. No AWS credentials live on the phone. Warehouse and shelter screens read the position through `GET /orders/{id}/location`, which calls `GetDevicePosition` and answers only the order's own warehouse and shelter while the trip is active.

### 2.5 Configuration

Everything tunable lives in **SSM Parameter Store** under `/warmlink/<env>/`, with defaults set in the CDK app. Lambdas read it at cold start and cache it for 5 minutes, so a change needs no redeploy. The configurable values are:
- the Bedrock model ID and region,
- the priority weights (3, 1, 2), the days-waiting cap (7) and the cost factor (3),
- the island size limit (40),
- the radius bands, ping window (30 min), per-round ping cap (10) and quiet hours,
- the cold-snap thresholds (4 °C, 10 °C / 4.5 °C), the 12 h cooldown, the 48 h maximum snap and the 4 h lead time,
- the per-category piece-weight ranges,
- the OTP attempts and expiry.

## 3. DynamoDB tables

| Table | PK | SK | Notes |
|---|---|---|---|
| `Users` | `userId` | | role, phone, email, state and city/district (warehouse and shelter), profile fields, stay locations, `available` flag (FR-3.0). GSI on phone, GSI on email, GSI on role+district for admin views and the cold-snap watcher. Volunteer queries filter on `available = true`. `status` (`pending`, `active`, `deactivated`; FR-2.6, FR-6.6) is checked by every API call and agent query. Phone and email uniqueness: signup writes `phone#<number>` and `email#<address>` items with a conditional put, because GSIs can't enforce uniqueness. |
| `Bundles` | `warehouseId` | `bundleId` | category, size, type, count, availableCount, estimated weight per piece. GSI on bundleId. |
| `Requests` | `shelterId` | `requestId` | line items, instructions, status. |
| `Orders` | `orderId` | | runId, warehouse, shelter, lines (bundleId × qty), weight, preference, round, status, volunteerId, OTP. GSIs on warehouseId+status, shelterId+status, volunteerId+status. |
| `Pings` | `orderId` | `volunteerId` | round, sentAt, response. Enforces "never ping the same volunteer twice" (FR-8.4). TTL for cleanup. |
| `AgentRuns` | `agent` | `startedAt` | instance/island, status (`committing`, `committed`, `partial`, `failed`), inputs summary, validated output, reasoning, cut pairs (FR-6.3, 2.1a step 8). |
| `Config` | `pk` | | the run lock row, plus per district: the active cold-snap flag with its start time, and the last cold-snap run time (FR-7.6). |

## 4. Build order (hackathon)

1. Infra skeleton: Cognito, API Gateway, DynamoDB tables, web app shell with role-based login.
2. Warehouse bundles and shelter requests (FR-4, FR-5.1–5.4).
3. Request reader and weight estimator, then the island builder, then Agent-1 (rank, AI picks, validate, pack, reasons) with Strands on Bedrock, plus the admin "run now" button.
4. Agent-2 and pings, then accept/confirm with first-accept-wins.
5. My orders and trip grouping, then the delivery flow screens (DF-1 to DF-11), distance checks and OTP.
6. Agent-3 rounds, the cancel-after-Round-4 path and quiet hours.
6a. Cold-snap watcher with Open-Meteo, and the admin "simulate cold snap" trigger.
7. Capacitor build with background location.
8. Seed data and a demo script that runs the full loop through manual triggers.

**Demo freeze:** once step 5 works end to end (request, run, ping, accept, delivery, OTP), that loop is frozen. Steps 6 to 8 are added on top, behind admin triggers, and must not change it.

## 5. Risks by version

There are two versions: v1 is the hackathon build, with nothing cut, and v2 is everything in REQUIREMENTS §11.

### v1 (hackathon)

| Risk | Why it's risky | Mitigation |
|---|---|---|
| AI picks warehouses (FR-7.3 step 2) | LLMs slip on trade-offs that involve numbers, so a run can be rejected 3 times and save nothing. | The validator plus 3 retries. The admin "run now" button reruns it. Log rejection counts per run so the demo seed data can be tuned. |
| Scope: the full spec in one hackathon | 4 roles, about 9 Lambdas (3 calling Bedrock), Agent-3 timers, trip grouping, OTP and background tracking. | Follow the build order strictly. Keep the loop demoable after steps 3, 4 and 5 so a late feature can't break it. |
| Capacitor background location | iOS needs "Always" permission and a real device. Android needs a foreground service notification. | Demo on Android. Test on a real phone on day 1, not on the last day. |
| Agent-3 one-off schedules | One EventBridge schedule per round per order. Leftover schedules pile up, and a missed one stalls the order. | Use `ActionAfterCompletion: DELETE`. The stuck-round sweep (every 30 min) fires Agent-3 for any order whose timer was missed. Agent-2 never touches orders past Round 1. |
| First accept wins under retries (Q7) | Two quick accepts, or a retried request, could confirm two volunteers or tell the winner they lost. | A conditional write, plus an idempotency key from the ping ID. |
| Overlapping runs (FR-7.3c) | A cold-snap run and a scheduled run could reserve the same stock. | The run lock, plus conditional writes when saving. |
| Email limits | Cognito's default sender allows about 50 emails a day, and SES starts in a sandbox. | Enough for the demo. Request SES production access before any real launch. |
| Trip grouping inside the delivery flow | It multiplies the screen states (once per warehouse, once per shelter, one OTP per order). | Build single-order trips first, then add grouping as a loop over the same steps. |
| Bedrock access and latency | Model access must be enabled in the region. The 5 AM run makes many calls, one per instance. | Turn on model access on day 1. Check the quota in the chosen region (ap-south-1 or us-east-1). |
| Cold-snap weather source | IMD has no simple public API, and an Open-Meteo outage would stop triggers. | Use Open-Meteo minimum temperatures, with the admin simulate trigger for the demo. |
| SMS in India | Needs DLT registration. | Push and in-app only in v1. |

### v2

| Risk | Why it's risky |
|---|---|
| Native app rewrite | It duplicates the whole client. Only worth it if Capacitor tracking proves unreliable. |
| Phone verification | SMS OTP needs DLT in India. (Email verification is already in v1, FR-2.4a.) |
| Voice input for instructions | Indian languages and accents need Transcribe language support, plus a review UI. |
| Size substitution | Fairness rules and shelter consent get harder. |
| Volunteer time slots | Matching becomes scheduling, which is a much harder problem than distance bands. |

## 6. Open

- Which Bedrock model and region to use: decided later on cost. These are configuration values (2.5).
