# Warm Link demo

The demo uses the Assignment fixture (`backend/tests/fixtures/assignment/`): 3 Hyderabad warehouses, 6 shelters and
25 volunteers, with their bundles and open requests. Every one of them becomes a real login on the dev stack.

## Before the demo (10 minutes)

1. Sign in to AWS: `aws login --profile warmlink`, then load the credentials:
   `eval "$(aws configure export-credentials --profile warmlink --format env)"` and `export AWS_DEFAULT_REGION=ap-south-1`.
2. Make sure `app/cdk-outputs.json` exists (it comes from `cdk deploy`).
3. Seed. Pick a Gmail address you own and a password (8+ characters, upper and lower case, a number). Neither is stored
   in the repo; Cognito sends no emails.

   ```
   DEMO_EMAIL=you@gmail.com DEMO_PASSWORD='...' uv run python -m warmlink.demo seed
   ```

   Each fixture user logs in as `you+wl-<id>@gmail.com` with that password, for example:

   | Login | Who |
   |---|---|
   | `you+wl-admin@gmail.com` | Admin |
   | `you+wl-w1@gmail.com` | Secunderabad Relief Store (warehouse) |
   | `you+wl-s1@gmail.com` | Begumpet Night Shelter |
   | `you+wl-v02@gmail.com` | Rahul, a volunteer pinged for every Secunderabad delivery |

   Others follow the same pattern: `w2`, `w3`, `s2` to `s6`, `v01` to `v25`.
4. Install the app on the phone (`app/`):
   `npm run build && ANDROID_HOME=~/.local/share/Andriod/sdk npx cap run android --target <device>`.
   Allow notifications, and location "all the time" when a trip starts.

Pings only go out between 6 AM and 10 PM IST. Outside that window the run still makes orders, and volunteers are pinged
at 6 AM.

## The flow (about 8 minutes)

Three screens: a laptop browser (`cd app && npm run dev`) for the warehouse and shelter, the phone for Rahul.

1. **Shelter asks** (browser, `s1`): Begumpet Night Shelter already has open requests; raise one more and show the
   "We read this as" urgencies.
2. **Allocation** (browser, `admin`): tap **Run allocation now**. In about a minute the warehouse (`w1`) sees its new
   deliveries, and the shelter (`s1`) sees what is coming.
3. **Ping** (phone, `v02`): a push arrives; **Deliveries near you** shows weight and distances, but no addresses yet.
   Tap **Accept**: "Waiting for confirmation", then confirmed. The warehouse is told who will collect.
4. **Trip**: **My orders** → tick the Begumpet delivery → **Start trip**. The address and phone now show.
5. **Warehouse**: on the phone, **Reached warehouse** shows only within 100 m of the real address; away from it the
   phone shows **I'm here** instead, so tap that. The warehouse screen then says "GPS couldn't place them: check in
   person before confirming". In the browser (`w1`): **Volunteer reached**, then **Goods given**. On the
   phone: **Goods received**.
6. **Shelter**: phone **I'm here** (or **Reached shelter** within 100 m); browser (`s1`) **Volunteer reached**; phone **Goods
   delivered**. The shelter screen shows a 6-digit code; type it on the phone. The delivery is complete and the
   stock shows as delivered.
7. **Cold snap** (browser, `admin`, optional): **Simulate cold snap** in district `Hyderabad`. Blankets and
   sweaters jump in urgency and an extra run starts for that district; its orders' reasons begin with
   "cold-wave alert". (Before 6 AM or after 10 PM only the boost applies, at the next run.) The real watcher checks
   Open-Meteo every 3 hours.
8. **What else happens by itself** (talk track): nobody accepts → the order moves to wider rounds, then back into
   the next run; nobody picks it up → the 4:30 sweep cancels it and gives the stock back.

## After the demo

```
DEMO_EMAIL=you@gmail.com uv run python -m warmlink.demo reset
```

This removes the demo's logins, rows, orders, pings, runs, round timers, tracked positions and push endpoints, and
nothing else.

Bedrock isn't enabled on the account yet, so reasons are template text, urgencies default to 3, and piece weights are
category mid-points.
