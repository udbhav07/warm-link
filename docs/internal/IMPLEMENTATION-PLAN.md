# Warm Link: Implementation Plan (v1)

Status: draft
Requirements: [REQUIREMENTS.md](REQUIREMENTS.md). FR numbers below refer to that document.

## 1. AWS stack

| Need | Service |
|---|---|
| Business logic and API handlers | **AWS Lambda** |
| AI agents | **Amazon Bedrock** models run through the **Strands Agents** SDK, inside Lambda |
| Queues between steps | **Amazon SQS** |
| Schedules and event routing | **Amazon EventBridge** (Scheduler for crons and one-off timers, plus event bus rules) |
| Database | **Amazon DynamoDB** |
| Live tracking | **Amazon Location Service** (trackers) |

Also needed, though not yet named (to confirm):
- **API Gateway** (HTTP API) in front of the Lambdas.
- **Cognito** for the shared login, with a `role` attribute.
- **SNS** for SMS and push.
- **S3 + CloudFront** (or Amplify Hosting) to serve the web app.

Client: one web app for all roles, wrapped with **Capacitor** for the mobile builds. Volunteers need background location (FR-9.2), which a browser PWA can't do once the screen locks. `@capacitor-community/background-geolocation` covers that (an Android foreground service, and "Always" permission on iOS). We may convert to a native app in the next version if needed.

## 2. Components

### 2.1 Agents

| Agent | Trigger | What runs |
|---|---|---|
| Agent-1, allocation (FR-7) | EventBridge Scheduler cron at 05:00 and 17:00 IST | A fan-out Lambda puts one message per state on the `allocation` SQS queue (FR-7.0a). Each message starts one Agent-1 Lambda running a Strands agent on Bedrock for that state. See 2.1a. |
| Agent-2, Round 1 matching (FR-8.1) | EventBridge Scheduler cron at 08:00 and 18:00 IST | A Lambda that finds eligible volunteers within 0–5 km and puts one message per ping on the `pings` SQS queue. |
| Agent-3, Rounds 2–4 (FR-8.3) | A one-off EventBridge Scheduler timer created when each round opens, firing when the ping window closes | A Lambda that, for each order still unassigned, either moves it to the next band and queues the pings, or cancels it after Round 4 (FR-8.5) or at quiet hours (FR-8.6). |

### 2.1a Agent-1 pipeline (one accurate output, FR-7.2, FR-7.3b)

1. **Pre-compute in code, not the LLM, for one state:** open request lines, bundles with Available pieces grouped by warehouse, category, size and type, the warehouse → shelter distance matrix, and volunteer supply per warehouse → shelter pair (FR-7.1). Only volunteers with `available = true` are read, so the others never reach the agent. The model never does arithmetic on distances.
2. **Strands agent on Bedrock** gets this as structured input, with a tool for weight estimation (FR-7.3a). It parses each request's instructions for urgency and type preferences (FR-7.3) and returns a structured result (orders: warehouseId, shelterId, lines of bundleId × qty, estWeightKg, preference, reason), using Strands structured output.
3. **A validator in code** runs the FR-7.3b checks. On failure it feeds the errors back to the agent, up to 3 tries.
4. **Resumable commit:** the validated output is first saved on the `AgentRuns` row with status `committing`. Each order is then written in its own `TransactWriteItems`, which creates the order and moves its quantities from Available to Reserved together (each transaction is capped at 100 items, so one order per transaction). Order IDs are fixed (`runId#n`) and created only if absent, so if the Lambda dies partway, a retry finishes the same saved plan and skips the orders already written. The run is marked `committed` at the end. Without this, a crash after some of the orders would leave half a run saved, and a fresh re-run would allocate on top of it.

Agent-2 and Agent-3 are distance and filter rules, so they are plain Lambdas and don't call Bedrock. That keeps them fast, cheap and predictable. They can become Strands agents later if needed.

The round timer uses EventBridge Scheduler rather than SQS delay because SQS delays max out at 15 minutes and the ping window is 30 minutes (FR-3.3).

Every agent can also be started manually through an admin API endpoint (FR-6.4), which invokes the same Lambda.

### 2.2 Queues (SQS)

| Queue | Producer | Consumer |
|---|---|---|
| `allocation` | Agent-1 fan-out (one message per state) | The Agent-1 Lambda |
| `pings` | Agent-2, Agent-3, re-queues (FR-3.7, FR-3.8) | The notifier Lambda, which sends push or SMS |
| `notifications` | Any state change (FR-9.4) | The notifier Lambda |

Each queue has a dead-letter queue, and messages land there after 3 failed attempts.

### 2.3 Events (EventBridge)

- Delivery state changes are published on the bus as `delivery.status.changed` and fan out to the notifications queue.

### 2.4 Key mechanics

- **First accept wins (FR-3.4):** a DynamoDB conditional write sets `volunteerId` on the order only if it is still empty. Later accepts fail the condition and get the "Another volunteer has taken this order" message. Handling a retried Accept from the winner is open (Q7). An Accept is also refused if the volunteer's `available` flag is off (FR-3.0).
- **Ping expiry (FR-3.3):** checked from `sentAt` when an Accept arrives. TTL only cleans up old rows later, and can run hours late.
- **Trip grouping (FR-3.4b):** the API checks the distance and total-weight rules when the volunteer starts a grouped trip.
- **Delivery steps (DF-1 to DF-11):** each button is an API call that does a conditional update from the expected previous status, so steps can't be skipped or run twice.
- **Reached check (FR-9.3):** on Reached warehouse or Reached shelter, the API reads the volunteer's last position from the tracker and accepts the tap only within 100 m.
- **OTP (FR-5.7):** generated when the volunteer taps Goods delivered and stored on the order with an expiry and an attempt counter.
- **Tracking (FR-9.2):** the app sends positions to the Location tracker only from Start trip until the delivery ends.

## 3. DynamoDB tables

| Table | PK | SK | Notes |
|---|---|---|---|
| `Users` | `userId` | | role, phone, state (warehouse and shelter), profile fields, stay locations, `available` flag (FR-3.0). GSI on phone, GSI on role+state for the per-state Agent-1 input. Volunteer queries filter on `available = true`. |
| `Bundles` | `warehouseId` | `bundleId` | category, size, type, count, availableCount, estimated weight per piece. GSI on bundleId. |
| `Requests` | `shelterId` | `requestId` | line items, instructions, status. |
| `Orders` | `orderId` | | runId, warehouse, shelter, lines (bundleId × qty), weight, preference, round, status, volunteerId, OTP. GSIs on warehouseId+status, shelterId+status, volunteerId+status. |
| `Pings` | `orderId` | `volunteerId` | round, sentAt, response. Enforces "never ping the same volunteer twice" (FR-8.4). TTL for cleanup. |
| `AgentRuns` | `agent` | `startedAt` | state, status, inputs summary, validated output, reasoning (FR-6.3, 2.1a step 4). |

## 4. Build order (hackathon)

1. Infra skeleton: Cognito, API Gateway, DynamoDB tables, web app shell with role-based login.
2. Warehouse bundles and shelter requests (FR-4, FR-5.1–5.4).
3. Agent-1 with Strands on Bedrock, per-state fan-out, plus the admin "run now" button.
4. Agent-2 and pings, then accept/confirm with first-accept-wins.
5. My orders and trip grouping, then the delivery flow screens (DF-1 to DF-11), distance checks and OTP.
6. Agent-3 rounds, the cancel-after-Round-4 path and quiet hours.
7. Capacitor build with background location.
8. Seed data and a demo script that runs the full loop through manual triggers.

## 5. Open

- Q7 and Q8 in the requirements.
- Which Bedrock model to use for Agent-1.
- IaC tool: SAM, CDK or Terraform.
