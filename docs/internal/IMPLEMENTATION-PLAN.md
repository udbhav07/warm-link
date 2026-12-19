# Warm Link: Implementation Plan (v1)

Status: draft
Requirements: [REQUIREMENTS.md](REQUIREMENTS.md). FR numbers below refer to that document. High-level view (API, access matrix, flows, targets): [HLD.md](HLD.md).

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

Also used (confirmed 2026-12-19):
- **API Gateway** (HTTP API) in front of the Lambdas.
- **Cognito** for the shared login, with a `custom:role` attribute the app client cannot write. Public signup is for volunteers only (FR-2.2): a pre-signup trigger rejects any other role, and a post-confirmation trigger writes `custom:role = volunteer` with admin credentials, so nobody can sign up as warehouse, shelter or admin (FR-2.3). The root admin email (FR-2.3) is a constant in the shared backend code: post-confirmation gives that verified email `custom:role = admin`, and the deactivate endpoint refuses it. Warehouse, shelter and admin accounts are created by an admin-only endpoint (FR-6.1, FR-6.7) with `AdminCreateUser`: it sets `custom:role` on the server, Cognito emails a temporary password, and the user sets their own at first login (FR-2.4a). The same call writes the Users row and the `phone#`/`email#` uniqueness items. The Cognito username is a generated UUID, with email as a sign-in alias. Login goes through a server-side `POST /login` Lambda (FR-2.4): it takes phone or email plus password, resolves a phone through the Users phone GSI on the server (Cognito allows phone sign-in only for verified phones, which is v2), and calls `AdminInitiateAuth` with the `ADMIN_USER_PASSWORD_AUTH` flow enabled on the app client. It returns tokens only, never the email, and the same error for every failure. An Admin-created user's first login gets Cognito's `NEW_PASSWORD_REQUIRED` challenge instead of tokens: `POST /login` returns only the challenge session, and `POST /login/new-password` (same Lambda, L3) sends the new password with `AdminRespondToAuthChallenge` and returns tokens. Cognito's built-in email verification code covers volunteer signup (FR-2.4a) with no extra service. The `phone#` and `email#` uniqueness items are written by the post-confirmation trigger, not at signup, so an unverified signup can't squat an email or phone. A daily job deletes Cognito users still unconfirmed after 24 h. For the hackathon, Cognito's default email sender is enough (limited to about 50 emails a day). Before real use, switch Cognito to send through **SES** (one setting), after requesting SES production access, because SES starts in a sandbox that only sends to verified addresses.
- **SNS** for push (Android through FCM). Push reaches the Capacitor app, which all roles install (FR-9.4); device tokens and SNS endpoint ARNs are stored on the Users row. The plain web app stays as a fallback that polls the Notifications table every 30 s. SMS to Indian numbers needs DLT sender and template registration (TRAI rules), which can take longer than the hackathon, so v1 is push and in-app only, and SMS waits for DLT approval.
- **S3 + CloudFront** (or Amplify Hosting) to serve the web app.

Client: one web app for all roles, wrapped with **Capacitor** for the mobile builds. Volunteers need background location (FR-9.2), which a browser PWA can't do once the screen locks. `@capacitor-community/background-geolocation` covers that (an Android foreground service, and "Always" permission on iOS). We may convert to a native app in the next version if needed.

## 2. Components

### 2.1 Agents

| Agent | Trigger | What runs |
|---|---|---|
| Agent-1, allocation (FR-7) | EventBridge Scheduler cron at 05:00 and 17:00 IST, and cold-snap triggers (FR-7.6) | An island-builder Lambda builds the delivery islands (2.1b) and puts one message per instance on the `allocation` SQS queue. Each message starts one Agent-1 Lambda running a Strands agent on Bedrock. See 2.1a. |
| Request reader (FR-5.2a) | Request submitted or edited (API) | A Lambda that makes one Bedrock call to turn the instructions into urgency (1 to 5) and a type preference per line, and stores them on the request. On a Bedrock error, refusal, or empty or malformed JSON, it stores urgency 3 with no preference and flags the request to Admin. |
| Weight estimator (FR-4.1, FR-7.3a) | Bundle saved (API) | A Lambda that makes one Bedrock call to estimate the weight of one piece, and stores it on the bundle. On a Bedrock error or unusable output, it stores the middle of the category's range and flags the bundle to Admin. |
| Cold-snap watcher (FR-7.6) | EventBridge Scheduler every 3 h | A Lambda that reads Open-Meteo forecast and past-7-day minimums for each district with shelters and applies the FR-7.6 rule. On a cold snap, it marks the district active, with a start time. It clears the mark when neither condition holds or after 48 h. Agent-1 adds the +2 boost when it reads lines from active districts. An extra Agent-1 run (then Agent-2) starts only from 6 AM, only if at least 4 h remain before both the next scheduled run and 10 PM, and only if the district's last cold-snap run was over 12 h ago. A snap ended by the 48 h cap stays off until a check where neither condition holds. If Open-Meteo fails, it flags Admin. |
| Pickup deadline sweeper (FR-3.8) | EventBridge Scheduler every 30 min, plus 04:30, 04:50, 16:30 and 16:50 IST | A Lambda that cancels confirmed orders whose own `deadline` (the later of the run deadline and accept time + 90 min) has passed and that are not yet at Goods given, returning their quantities to Available and their lines to Open. Orders in `at_warehouse` or `wh_volunteer_reached` are skipped and cancelled only if still there 30 minutes after their deadline. The 04:50 and 16:50 runs finish before the island builder takes the lock at 05:00 and 17:00. |
| Stuck-round sweep (FR-8.3) | EventBridge Scheduler every 30 min | A Lambda that fires Agent-3 for any order whose round window closed over 5 minutes ago without its timer firing. Outside quiet hours it also puts a `round1` message for any run whose `awaiting_volunteer` orders still have no round once the run's start time plus its maximum duration has passed (for example, its message went to the DLQ). |
| Agent-2, Round 1 matching (FR-8.1) | A `{runId}` message on the `round1` SQS queue, sent when that Agent-1 run ends (see Run lock below) | A Lambda that, for that run's orders not yet in Round 1, finds eligible volunteers within 0–5 km and puts one message per ping on the `pings` SQS queue. If the message arrives in quiet hours (FR-8.6, for example after the 5 AM run), it creates a one-off EventBridge schedule that re-sends it at 06:00 and stops. Because each message names its own run, a cold-snap run never hides the orders of an earlier run. |
| Agent-3, Rounds 2–4 (FR-8.3) | A one-off EventBridge Scheduler timer created when each round opens, firing when the ping window closes | A Lambda that, for each order still unassigned, either moves it to the next band and queues the pings, or cancels it after Round 4 (FR-8.5) or at quiet hours (FR-8.6). It advances an order only with a conditional update on `status = awaiting_volunteer AND round = N`, so a duplicate timer (Scheduler delivers at least once) or the stuck sweep can't skip or repeat a round. A band with zero eligible volunteers moves straight to the next one. Every round entry, including a re-entry after a volunteer cancel (FR-8.7), creates a uniquely named timer (`orderId#round#attempt`). |

### 2.1a Agent-1 pipeline (one accurate output, FR-7.2, FR-7.3, FR-7.3b)

1. **Pre-compute in code for one instance:** open request lines with their stored urgency and preference, merged bundles with stored piece weights, the warehouse → shelter distance matrix, and volunteer supply per pair (count, capacities, median). Only volunteers with `available = true` are read. The model never does arithmetic on distances.
2. **Rank (code):** the FR-7.3 step 1 priority loop gives an ordered list of (shelter, line, qty).
3. **Pick warehouses (Strands agent on Bedrock):** for each ranked line, the agent gets the candidate warehouses with distance, stock, supply and reference cost. Rank's own warehouse assignment comes as the default, with the stock each warehouse has left after the other lines' defaults. The agent returns `{line, picks: [{warehouseId, qty, why}]}` through Strands structured output.
4. **A pick validator in code** checks the picks: stock not exceeded in total, the pair has supply, and quantities are at or below the ranked line (a short pick is fine, and the rest stays Open). On failure, it feeds the errors back to the agent, up to 3 tries. After the third rejection, the instance uses rank's own default warehouse assignment from step 2, which passes this check by construction, and marks the run `ai_fallback` with an Admin flag (FR-7.3b).
5. **Pack (code):** first-fit-decreasing into boxes of at most the pair's median capacity (FR-7.3 step 3). Merged bundle rows are then expanded back to Bundle IDs, taking the bundles with the most Available pieces first (FR-7.1). The same helper is used to batch islands in 2.1b.
6. **Reasons (Strands agent):** one short reason per order, from the decision trace. If the call fails or skips an order, a template reason is built from the trace instead (FR-7.4). A missing reason never fails the run.
7. **Full FR-7.3b check** on the finished orders. Packing and weight failures are code bugs, so they fail the run and are never retried through the AI.
8. **Resumable commit:** the validated output is first saved on the `AgentRuns` row with status `committing`. Each order is then written in its own `TransactWriteItems`, which creates the order and moves its quantities from Available to Reserved together. Each update is conditioned on `availableCount >= qty` for the bundle and `openQty >= qty` for the request line. If a condition fails, that order is skipped, the run is marked `partial`, and the pieces stay Open (FR-7.3c). Each transaction is capped at 100 items, so there is one order per transaction. DynamoDB rejects a transaction that touches the same item twice, so changes are first grouped by item: one Update per bundle (all its quantity changes and conditions together) and one per request (all its line changes and conditions together). The same grouping is used by the swap (FR-4.7a) and every cancel. Order IDs are fixed (`runId#n`) and created only if absent, so if the Lambda dies partway, a retry finishes the same saved plan and skips the orders already written. The run is marked `committed` at the end. Without this, a crash after some of the orders would leave half a run saved, and a fresh re-run would allocate on top of it.

**Run lock (FR-7.3c):** the island builder takes the lock once per run, before it fans out: a lock row (`Config` table, `pk = agent1#lock`) holding the runId, written with a conditional put and an expiry longer than a run's maximum duration (well over the 15-minute Lambda limit plus queue retries). Instance Lambdas of the same run never touch the lock. Each instance has its own `AgentRuns` row, keyed `runId#instanceN`, holding its saved plan, so a retried SQS message finds its own `committing` plan and resumes it. An instance marks itself done (committed, partial, ai_fallback or failed) with a conditional update from its running status, so a retry can't count twice. The instance whose update leaves no running siblings releases the lock and puts `{runId}` on the `round1` queue (even for a partial run; a failed run has no orders, so Agent-2 finds nothing). The `allocation` queue's visibility timeout is longer than the Agent-1 Lambda timeout, so a slow instance isn't redelivered while it's still running. A run that finds the lock held by another runId (for example, a cold snap during the 5 AM run) is retried 10 minutes later through a one-off EventBridge schedule. A retried cold-snap run checks the FR-7.6 time window again first.

### 2.1b Island builder (FR-7.0a)

The island builder is plain code, not part of Agent-1, and runs to completion before any Agent-1 instance starts. Each `allocation` message carries the shelter and warehouse IDs of one instance, and the instance reads only those.

1. Build a graph: one node per shelter with open lines and per warehouse with matching stock, and an edge for each pair with volunteer supply of at least 1.
2. `networkx.connected_components` gives the islands. Splitting here is exact, because no goods can cross between components.
3. An island over 40 shelters is split with `networkx.community.louvain_communities` (fixed `seed`, so reruns give the same split). Edges cut by the split are logged on the AgentRuns row.
4. Islands are batched into instances with first-fit-decreasing, up to 40 shelters per instance.

Agent-2 and Agent-3 are distance and filter rules, so they are plain Lambdas and don't call Bedrock. That keeps them fast, cheap and predictable. They can become Strands agents later if needed.

The round timer uses EventBridge Scheduler rather than SQS delay: the 15-minute window (FR-3.3) is exactly the SQS delay maximum, so the window could never be raised later, and a one-off schedule per round is easy to see and delete.

Every agent can also be started manually through an admin API endpoint (FR-6.4), which invokes the same Lambda.

### 2.2 Queues (SQS)

| Queue | Producer | Consumer |
|---|---|---|
| `allocation` | Island builder (one message per instance, 2.1b) | The Agent-1 Lambda |
| `round1` | The last Agent-1 instance of a run, the stuck-round sweep, and the 06:00 quiet-hours re-send | The Agent-2 Lambda |
| `accepts` (FIFO, grouped by orderId) | The accept API (L5) | The accept processor Lambda |
| `pings` | Agent-2, Agent-3, re-queues (FR-3.7) | The notifier Lambda, which sends push (SMS is v2) |
| `notifications` | Any state change (FR-9.4) | The notifier Lambda |

Each queue has a dead-letter queue, and messages land there after 3 failed attempts.

### 2.3 Events (EventBridge)

- Delivery state changes are published on the bus as `delivery.status.changed` and fan out to the notifications queue.

### 2.4 Key mechanics

- **Accept queue (FR-3.4):** `POST /pings/{orderId}/accept` (L5) checks the ping is under 15 minutes old (FR-3.3), puts the accept on the `accepts` SQS **FIFO** queue with `MessageGroupId = orderId` (so accepts for one order are handled strictly one at a time, while different orders run in parallel) and `MessageDeduplicationId = pingId`, marks the ping `pending`, and returns at once. The app shows "Waiting for confirmation" and polls `GET /pings/{orderId}/status` every 2 s until the ping is `won` or `lost`. The accept processor Lambda reads the queue and does the first-accept-wins write below, then sets the ping to `won` or `lost`.
- **First accept wins (FR-3.4):** inside the accept processor, a DynamoDB conditional write sets `volunteerId` on the order only if it is still empty, as a second guard behind the queue. Later accepts fail the condition and get the "Another volunteer has taken this order" message. The Accept carries the ping ID, so a retried Accept from the winner sees its own volunteerId already set and returns "confirmed" (Q7). An Accept is also refused if the volunteer's `available` flag is off (FR-3.0) or their account isn't active. The same transaction increments a per-volunteer, per-day trip counter only if it is below their trips per day (one more in Round 4, FR-8.2b), and checks the order weight and distances against their own limits plus the round's allowance (FR-3.1, FR-8.2a), so a volunteer pinged for several orders can't accept past their limit. The counter lives in the `TripCounters` table, keyed by volunteer and IST date. A cancel before `goods_given` (volunteer, warehouse or Admin) decrements the counter for the day the order was confirmed, in the same transaction as the cancel. A deadline expiry does not. All eligibility rules (FR-3.1) live in one shared function used by Agent-2, Agent-3 and Accept.
- **Ping expiry (FR-3.3):** checked from `sentAt` when an Accept arrives. TTL only cleans up old rows later, and can run hours late.
- **Trip grouping (FR-3.4b):** the API checks the distance and total-weight rules when the volunteer starts a grouped trip.
- **Delivery steps (DF-1 to DF-11):** each button is an API call that does a conditional update from the expected previous status, so steps can't be skipped or run twice.
- **Order statuses:** `awaiting_volunteer` (with round 1 to 4) → `confirmed` → `trip_started` → `at_warehouse` → `wh_volunteer_reached` → `goods_given` → `goods_received` → `at_shelter` → `shelter_volunteer_reached` → `awaiting_otp` → `completed`. Side exits:
  - A volunteer cancel before `goods_given` returns to `awaiting_volunteer` in the same round, with a new timer (FR-3.7, FR-8.7).
  - The deadline sweeper moves an order past its own deadline and before `goods_given` to `expired` and returns the stock, except `at_warehouse` and `wh_volunteer_reached`, which get 30 more minutes (FR-3.8).
  - No volunteer after Round 4, or quiet hours, gives `unassigned` and returns the stock (FR-8.5, FR-8.6).
  - An Admin cancel before `goods_given` gives `cancelled` and returns the stock. After `goods_given` it gives `unresolved`, and the quantities move from Handed over to Unresolved. Then the warehouse's **Goods returned** gives `returned` (back to Available), or Admin's **Mark lost** gives `lost` (FR-6.5).
  - Five wrong OTPs set `otp_flagged` (DF-11).
- **Bundle swap (FR-4.7a):** one transaction, grouped per item, that releases the old bundle's quantity, reserves the new bundle's only if `availableCount` covers it, recomputes the order weight, and is refused if the weight exceeds the larger of the confirmed volunteer's carry capacity and the order weight they accepted (FR-8.2a) (or the pair's median before confirmation).
- **Reached check (FR-9.3):** on Reached warehouse or Reached shelter, the API reads the volunteer's last position from the tracker and accepts the tap only within 100 m. The **I'm here** path (DF-3, DF-7) sets `gpsUnverified = true` on the step, so the warehouse or shelter can confirm in person, and writes an audit record.
- **OTP (FR-5.7):** generated when the volunteer taps Goods delivered. Only a hash is stored on the order, with an expiry and an attempt counter that a regeneration doesn't reset. The plain code goes only to the shelter. Every volunteer-facing endpoint returns an explicit list of fields, never the stored row.
- **Logs:** every Lambda writes structured JSON logs with `runId`, `orderId` and `userId` where they apply, at entry, exit and each decision branch.
- **Tracking (FR-9.2):** the app posts positions to a `/location` API Lambda, which calls `BatchUpdateDevicePosition` on the tracker, only from Start trip until the delivery ends. No AWS credentials live on the phone. Warehouse and shelter screens read the position through `GET /orders/{id}/location`, which calls `GetDevicePosition` and answers only the order's own warehouse and shelter while the trip is active.

### 2.5 Configuration

Everything tunable lives in **SSM Parameter Store** under `/warmlink/<env>/`, with defaults set in the CDK app. Lambdas read it at cold start and cache it for 5 minutes, so a change needs no redeploy. The configurable values are:
- the Bedrock region and model IDs: `bedrock/region` (ap-south-1), `bedrock/agent1_model` (Claude Sonnet 5.5) and `bedrock/helper_model` (Claude Haiku 5.5, for the request reader and the weight estimator); see Requirements Q9,
- the priority weights (3, 1, 2), the days-waiting cap (7) and the cost factor (3),
- the island size limit (40),
- the radius bands, per-round weight tolerances (3%, 10%, 15%, 20%) and distance tolerances (10%, 10%, 15%, 15%; FR-8.2a), ping window (15 min), per-round ping cap (10) and quiet hours,
- the cold-snap thresholds (4 °C, 10 °C / 4.5 °C), the 12 h cooldown, the 48 h maximum snap and the 4 h lead time,
- the per-category piece-weight ranges,
- the OTP attempts and expiry.

## 3. DynamoDB tables

| Table | PK | SK | Notes |
|---|---|---|---|
| `Users` | `userId` | | role, phone, email, state and city/district (warehouse and shelter), profile fields, stay locations, `available` flag (FR-3.0). GSI on phone, GSI on email, GSI on role+district for admin views and the cold-snap watcher. Volunteer queries filter on `available = true`. `status` (`active`, `deactivated`; FR-2.6, FR-6.6) is checked by every API call and agent query. Phone and email uniqueness: volunteer confirmation or admin account creation writes `phone#<number>` and `email#<address>` items with a conditional put, because GSIs can't enforce uniqueness. |
| `Bundles` | `warehouseId` | `bundleId` | category, size, type, count, and one count per state: availableCount, reservedCount, handedOverCount, unresolvedCount, deliveredCount, lostCount, which always sum to count (FR-4.5). Estimated weight per piece. GSI on bundleId. Edit or delete only when every count except availableCount is 0. |
| `Requests` | `shelterId` | `requestId` | line items, instructions, status. |
| `Orders` | `orderId` | | runId, warehouse, shelter, lines (bundleId × qty), weight, preference, round, status, volunteerId, acceptedAt, deadline (FR-3.8), otpHash with expiry and attempt count, gpsUnverified flags. GSIs on warehouseId+status, shelterId+status, volunteerId+status, and status+deadline for the sweeper. |
| `Pings` | `orderId` | `volunteerId` | round, sentAt, response, and accept status (`pending`, `won`, `lost`; FR-3.4) read by `GET /pings/{orderId}/status`. The round is what Accept checks its limits against (FR-8.2a, FR-8.2b). Enforces "never ping the same volunteer twice" (FR-8.4). GSI on volunteerId for a volunteer's open pings. TTL for cleanup. |
| `AgentRuns` | `runId` | `instance` | one row per run (`instance = run`, with startedAt, trigger and lock info) plus one per instance (`instance = N`), with island, status (`running`, `committing`, `committed`, `partial`, `ai_fallback`, `failed`), inputs summary, validated output, reasoning, cut pairs (FR-6.3, 2.1a step 8). GSI on startedAt for the admin run list. |
| `Notifications` | `userId` | `ts` | type, text, read flag. What the in-app list and the web fallback poll show (FR-9.4). TTL after 30 days. |
| `TripCounters` | `volunteerId` | `date` (IST) | confirmed trips for that day (FR-3.1, plan 2.4). TTL after 7 days. |
| `AuditLog` | `entityId` | `ts` | who did what, from which status to which, plus flags such as gpsUnverified (§10 of the requirements). |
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

**Demo freeze:** once step 5 works end to end (request, run, ping, accept, delivery, OTP), that loop is frozen. Steps 6 to 8 are added on top, behind admin triggers, and must not change it. Deploy the demo to its own CDK stack and stop deploying to it at the freeze.

**Hour-20 checkpoint:** if the demo loop isn't working end to end by hour 20, the demo uses admin-triggered single-order trips (no grouping, cold snap off), and the rest is finished after. The island builder's Louvain split and batching are covered by unit tests only, not by demo time, since 6-shelter seed data never exercises them.

## 5. Risks by version

There are two versions: v1 is the hackathon build, with nothing cut, and v2 is everything in REQUIREMENTS §11.

### v1 (hackathon)

| Risk | Why it's risky | Mitigation |
|---|---|---|
| AI picks warehouses (FR-7.3 step 2) | LLMs slip on trade-offs that involve numbers, so a run can be rejected 3 times and save nothing. | The validator plus 3 retries, then rank's default picks (`ai_fallback`), so a run never ends empty. The admin "run now" button reruns it. Log rejection counts per run so the demo seed data can be tuned. |
| Scope: the full spec in one hackathon | 4 roles, 21 Lambdas (3 calling Bedrock; inventory in HLD §2.2), Agent-3 timers, trip grouping, OTP and background tracking. | Follow the build order strictly. Keep the loop demoable after steps 3, 4 and 5 so a late feature can't break it. |
| Capacitor background location | iOS needs "Always" permission and a real device. Android needs a foreground service notification. | Demo on Android. Test on a real phone on day 1, not on the last day. |
| Agent-3 one-off schedules | One EventBridge schedule per round per order. Leftover schedules pile up, and a missed one stalls the order. | Use `ActionAfterCompletion: DELETE`. The stuck-round sweep (every 30 min) fires Agent-3 for any order whose timer was missed. Agent-2 never touches orders past Round 1. |
| First accept wins under retries (Q7) | Two quick accepts, or a retried request, could confirm two volunteers or tell the winner they lost. | The FIFO `accepts` queue grouped by order, a conditional write, and the ping ID as the deduplication and idempotency key. |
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

None. The Bedrock models and region are decided (Requirements Q9).

## 7. Tests

pytest, with the Assignment seed data (design doc) as the shared fixture. Pure functions need no AWS. The DynamoDB tests run against moto.

| Area | Test | Catches |
|---|---|---|
| Rank (FR-7.3 step 1) | Pass A gives every shelter one piece before any gets two; the worked example gives X 5, Y 1; no piece is counted twice across shelters | A shelter getting zero; double-counted stock |
| Pick validator (FR-7.3b) | Over-stock, a pair with no supply, an over-ranked qty are each rejected; a short pick is accepted; after 3 rejections, rank's defaults are used and the run is `ai_fallback` | An empty run on stage |
| Pack (FR-7.3 step 3) | Boxes ≤ the pair's median capacity; a heavy single piece gets its own box ≤ the max; boxes per pair ≤ volunteers; merged rows expand to the fewest Bundle IDs | Overweight boxes, too many boxes |
| Islands (FR-7.0a) | Components are exact; Louvain with a fixed seed gives the same split; cut pairs are logged; batching stays ≤ 40 shelters | A nondeterministic split |
| Cold-snap window (FR-7.6) | Both trigger arms; 48 h cap and re-arm; 6 AM to 1 PM window; 12 h cooldown | An extra run at the wrong time |
| Commit grouping (2.1a step 8) | A two-line order from one request and two lines from one bundle each produce one Update per item and save | ValidationException on real orders |
| Run bookkeeping | A redelivered instance message resumes its own plan and doesn't count done twice; the last instance starts Agent-2 once | Agent-2 starting early or never |
| Status transitions (2.4) | A table test of every allowed and every refused transition | Skipped or repeated steps |
| Accept race (Q7) | Two concurrent accepts: exactly one wins; a retried accept from the winner returns confirmed; the trip limit and the toggle-off are enforced | Two volunteers on one order |
| Accept queue (FR-3.4) | Accepts for one order are processed in arrival order and one at a time, while two orders run in parallel; a duplicate message with the same pingId is processed once; a ping over 15 min old is refused before queuing; the ping goes `pending` then `won` or `lost`, and a status poll never sees `won` for two volunteers; a failed processor run retries without double-counting the trip | Two winners, a stuck loading screen |
| Round allowances (FR-8.2a, FR-8.2b) | For each round, a volunteer just inside capacity × (1 + weight allowance) and each max distance × (1 + distance allowance) is eligible and one just outside is not; the band itself never stretches; a volunteer in a 1 km overlap is pinged only in the earlier round; only Round 4 admits trips per day + 1; volunteers within their own limits come first in the 10-ping cap | Wrong people pinged, or the right ones skipped |
| Accept uses the ping's round | A Round 2 ping at capacity + 8% is accepted; the same weight from a Round 1 ping (+3%) is refused; a Round 4 ping is accepted at trips per day + 1, a Round 3 ping is not | Accept refusing what the round allowed |
| Deadline sweeper (FR-3.8) | Per-order deadline = later of run deadline and accept + 90 min; mid-handover orders skipped, then expired 30 min later; a 16:30 sweep during a manual run doesn't expire a fresh accept | A demo expiring mid-flow |
| Agent-3 (FR-8.3) | A duplicate timer is a no-op; a zero-ping round advances at once; a cancel creates a new timer | Skipped or stalled rounds |
| Swap and cancels (FR-4.7a, FR-6.5) | A swap is all-or-nothing and refused over capacity; an Admin cancel after Goods given goes to Unresolved, then returned or lost; bundle state counts always sum to count | Phantom or lost stock |
| Trip counter (TRIP-1) | A cancel before Goods given gives the slot back to the confirmed day; an expiry doesn't | Volunteers silently dropping out |
| Login and signup (FR-2.2, FR-2.4, FR-2.4a, FR-6.1, FR-6.7) | Phone and email login return tokens only; every failure gets the same error; uniqueness is claimed only after confirmation; a public signup always becomes Volunteer whatever role is sent (the root email becomes Admin); only an Admin can call `POST /admin/users`; an Admin-created user's first login returns only a challenge, and `POST /login/new-password` returns tokens | Email leak, identity squatting, self-made Warehouse/Shelter/Admin accounts, managers locked out |
| OTP (FR-5.7) | Volunteer endpoints never return OTP fields; regeneration keeps the attempt count | A volunteer finishing without the shelter |
