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
| Live tracking and 100 m geofences | **Amazon Location Service** (trackers and geofence collections) |

Also needed, though not yet named (to confirm):
- **API Gateway** (HTTP API) in front of the Lambdas.
- **Cognito** for the shared login, with a `role` attribute.
- **SNS** for SMS and push.
- **S3 + CloudFront** (or Amplify Hosting) to serve the PWA.

## 2. Components

### 2.1 Agents

| Agent | Trigger | What runs |
|---|---|---|
| Agent-1, allocation (FR-7) | EventBridge Scheduler cron at 05:00 and 17:00 IST | A Lambda running a Strands agent on Bedrock. See 2.1a. |
| Agent-2, Round 1 matching (FR-8.2) | EventBridge Scheduler cron at 08:00 and 18:00 IST | A Lambda that finds eligible volunteers within 0–5 km and puts one message per ping on the `pings` SQS queue. |
| Agent-3, Rounds 2–4 (FR-8.3) | A one-off EventBridge Scheduler timer created when each round opens, firing when the ping window closes | A Lambda that, for each order still unassigned, either moves it to the next band and queues the pings, or cancels it after Round 4 (FR-8.5). |

### 2.1a Agent-1 pipeline (one accurate output, FR-7.2, FR-7.3b)

1. **Pre-compute in code, not the LLM:** open request lines, Available items grouped by warehouse, category and size, the warehouse → shelter distance matrix, and per-warehouse volunteer supply (count and capacity list of volunteers with `available = true` within 15 km). The model never does arithmetic on distances.
2. **Strands agent on Bedrock** gets this as structured input, with tools for weight estimation (FR-7.3a) and urgency scoring of the instructions text. It returns a structured result (orders: warehouseId, shelterId, itemIds, estWeightKg, reason), using Strands structured output.
3. **A validator in code** runs the FR-7.3b checks. On failure it feeds the errors back to the agent, up to 3 tries.
4. **One commit:** a DynamoDB `TransactWriteItems` creates the orders and flips the items to Reserved together, so a half-saved allocation can't happen. (Transactions are capped at 100 items, so large runs are committed in chunks, one chunk per order.)

Agent-2 and Agent-3 are distance and filter rules, so they are plain Lambdas and don't call Bedrock. That keeps them fast, cheap and predictable. They can become Strands agents later if needed.

The round timer uses EventBridge Scheduler rather than SQS delay because SQS delays max out at 15 minutes and the ping window is 30 minutes (FR-3.3).

Every agent can also be started manually through an admin API endpoint (FR-6.4), which invokes the same Lambda.

### 2.2 Queues (SQS)

| Queue | Producer | Consumer |
|---|---|---|
| `pings` | Agent-2, Agent-3, re-queues (FR-3.7, FR-3.8) | The notifier Lambda, which sends push or SMS |
| `notifications` | Any state change (FR-9.4) | The notifier Lambda |

Each queue has a dead-letter queue, and messages land there after 3 failed attempts.

### 2.3 Events (EventBridge)

- Location Service geofence `ENTER` events (100 m around each warehouse and shelter) go to a Lambda that marks the volunteer as "near". That unlocks the **Reached** button (FR-9.3).
- Delivery state changes are published on the bus as `delivery.status.changed` and fan out to the notifications queue.

### 2.4 Key mechanics

- **First accept wins (FR-3.4):** a DynamoDB conditional write sets `volunteerId` on the order only if it is still empty. Later accepts fail the condition and get the "Not needed" message.
- **Delivery steps (FR-3.6):** each button is an API call that does a conditional update from the expected previous status, so steps can't be skipped or run twice.
- **OTP (FR-5.7):** generated when the volunteer taps Goods delivered and stored on the order with an expiry and an attempt counter.
- **Tracking (FR-9.2):** the PWA sends positions to the Location tracker only while a delivery is active.

## 3. DynamoDB tables

| Table | PK | SK | Notes |
|---|---|---|---|
| `Users` | `userId` | | role, phone, profile fields, stay locations, `available` flag (FR-3.0). GSI on phone. Volunteer queries filter on `available = true`. |
| `Items` | `warehouseId` | `itemId` | category, size, status, estimated weight. GSI on itemId. |
| `Requests` | `shelterId` | `requestId` | line items, instructions, status. |
| `Orders` | `orderId` | | warehouse, shelter, item IDs, weight, round, status, volunteerId, OTP. GSIs on warehouseId+status, shelterId+status, volunteerId+status. |
| `Pings` | `orderId` | `volunteerId` | round, sentAt, response. Enforces "never ping the same volunteer twice" (FR-8.4). TTL for cleanup. |
| `AgentRuns` | `agent` | `startedAt` | inputs summary, outputs, reasoning (FR-6.3). |

## 4. Build order (hackathon)

1. Infra skeleton: Cognito, API Gateway, DynamoDB tables, PWA shell with role-based login.
2. Warehouse inventory and shelter requests (FR-4, FR-5.1–5.4).
3. Agent-1 with Strands on Bedrock, plus the admin "run now" button.
4. Agent-2 and pings, then accept/confirm with first-accept-wins.
5. Delivery flow screens, geofences and OTP.
6. Agent-3 rounds and the cancel-after-Round-4 path.
7. Seed data and a demo script that runs the full loop through manual triggers.

## 5. Open

- Q2 in the requirements (an ID per item or per bundle) changes the `Items` table and the box labels.
- Which Bedrock model to use for Agent-1.
- IaC tool: SAM, CDK or Terraform.
