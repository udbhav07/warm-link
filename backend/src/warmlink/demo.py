"""Demo data (build step 8): the Assignment fixture as real, loggable accounts in a deployed stack, and a reset that
removes exactly what the demo made. Run from the repo root with the stack's AWS credentials:

    DEMO_EMAIL=you@gmail.com DEMO_PASSWORD='...' uv run python -m warmlink.demo seed
    DEMO_EMAIL=you@gmail.com uv run python -m warmlink.demo reset

Every fixture user becomes a Cognito login at DEMO_EMAIL with a +tag (you+wl-w1@gmail.com); Cognito sends nothing.
The email and password come only from the environment, so neither lands in git. Plus one Admin login (+wl-admin).
"""

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from warmlink.accounts.identity import create_user, email_key, phone_key
from warmlink.shared import db
from warmlink.shared.models import Bundle, Request, User

ROOT = Path(__file__).resolve().parents[3]
SEED = json.loads((ROOT / "backend/tests/fixtures/assignment/seed.json").read_text())
ADMIN = {"userId": "ADMIN", "role": "admin", "name": "Demo Admin", "phone": "+919899999999", "email": "admin@example.org"}
TAG = "wl-"


def _env() -> tuple[str, str]:
    outputs = json.loads((ROOT / "app/cdk-outputs.json").read_text())
    stack = next(iter(outputs.values()))
    os.environ.setdefault("TABLE_PREFIX", "warmlink-dev-")
    return stack["UserPoolId"], os.environ["TABLE_PREFIX"]


def demo_email(base: str, fixture_id: str) -> str:
    local, domain = base.lower().split("@")
    return f"{local}+{TAG}{fixture_id.lower()}@{domain}"


def _people() -> list[dict]:
    return [*SEED["warehouses"], *SEED["shelters"], *SEED["volunteers"], ADMIN]


def seed(base: str, password: str) -> dict:
    pool, _ = _env()
    cognito = boto3.client("cognito-idp")
    subs: dict[str, str] = {}
    for p in _people():
        email = demo_email(base, p["userId"])
        try:
            created = cognito.admin_create_user(
                UserPoolId=pool, Username=email, MessageAction="SUPPRESS",
                UserAttributes=[{"Name": "email", "Value": email}, {"Name": "email_verified", "Value": "true"},
                                {"Name": "name", "Value": p["name"]}, {"Name": "phone_number", "Value": p["phone"]},
                                {"Name": "custom:role", "Value": p["role"]}],
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "UsernameExistsException":
                sys.exit(f"{email} already exists: run `reset` first.")
            raise
        sub = next(a["Value"] for a in created["User"]["Attributes"] if a["Name"] == "sub")
        try:
            cognito.admin_set_user_password(UserPoolId=pool, Username=email, Password=password, Permanent=True)
            row = {**p, "userId": sub, "email": email, "createdAt": p.get("createdAt") or datetime.now(UTC).isoformat()}
            create_user(User.model_validate(row))
        except Exception:
            cognito.admin_delete_user(UserPoolId=pool, Username=email)  # no login without its row
            raise
        subs[p["userId"]] = sub
    for b in SEED["bundles"]:
        bundle = Bundle.model_validate({**b, "warehouseId": subs[b["warehouseId"]]})
        db.table("Config").put_item(Item={"pk": f"bundle#{bundle.bundle_id}", "warehouseId": bundle.warehouse_id},
                                    ConditionExpression="attribute_not_exists(pk)")  # a real bundle owns this ID
        db.table("Bundles").put_item(Item=db.to_ddb(bundle.to_item()))
    for r in SEED["requests"]:
        request = Request.model_validate({**r, "shelterId": subs[r["shelterId"]]})
        db.table("Requests").put_item(Item=db.to_ddb(request.to_item()))
    return {"logins": len(subs), "bundles": len(SEED["bundles"]), "requests": len(SEED["requests"])}


def _query(table: str, key: str, value: str, index: str | None = None) -> list[dict]:
    kwargs = {"KeyConditionExpression": Key(key).eq(value), **({"IndexName": index} if index else {})}
    items = []
    while True:
        page = db.table(table).query(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _delete(table: str, items: list[dict], *keys: str) -> int:
    with db.table(table).batch_writer() as w:
        for i in items:
            w.delete_item(Key={k: i[k] for k in keys})
    return len(items)


def reset(base: str) -> dict:
    """Only what belongs to the demo accounts: their rows, orders, pings, runs, timers, positions and logins."""
    pool, prefix = _env()
    cognito = boto3.client("cognito-idp")
    done: dict[str, int] = {}
    users: dict[str, dict] = {}  # sub -> Users row, found through each demo email's claim row
    for p in _people():
        claim = db.table("Users").get_item(Key={"userId": email_key(demo_email(base, p["userId"]))}).get("Item")
        row = db.table("Users").get_item(Key={"userId": claim["ownerId"]}).get("Item") if claim else None
        if row:
            users[row["userId"]] = row
    index = {"warehouse": ("warehouseId", "byWarehouseStatus"), "shelter": ("shelterId", "byShelterStatus"),
             "volunteer": ("volunteerId", "byVolunteerStatus")}
    found = {o["orderId"]: o for sub, u in users.items() if u["role"] in index
             for o in _query("Orders", index[u["role"]][0], sub, index[u["role"]][1])}
    mixed = [oid for oid, o in found.items()
             if any(o.get(k) and o[k] not in users for k in ("warehouseId", "shelterId", "volunteerId"))]
    if mixed:  # deleting these would strand a real account's stock or request quantities
        sys.exit(f"Orders shared with non-demo accounts, cancel them first: {', '.join(sorted(mixed))}")
    orders, order_ids = list(found.values()), set(found)
    for oid in order_ids:
        done["pings"] = done.get("pings", 0) + _delete("Pings", _query("Pings", "orderId", oid), "orderId", "volunteerId")
        done["audit"] = done.get("audit", 0) + _delete("AuditLog", _query("AuditLog", "entityId", oid), "entityId", "ts")
    rows = db.all_pages(db.table("AgentRuns").scan)
    planned: dict[str, set] = {}
    for r in rows:
        planned.setdefault(r["runId"], set()).update(r.get("plannedOrderIds", []))
    # shortcut: a run that also planned real orders is kept whole, so its demo order IDs stay listed in it
    runs = {run for run, ids in planned.items() if ids and ids <= order_ids}
    for run in runs:
        done["runRows"] = done.get("runRows", 0) + _delete("AgentRuns", _query("AgentRuns", "runId", run), "runId", "instance")
    done["orders"] = _delete("Orders", orders, "orderId")
    scheduler = boto3.client("scheduler")
    for page in scheduler.get_paginator("list_schedules").paginate(NamePrefix=f"{prefix}r-"):
        for s in page["Schedules"]:
            target = scheduler.get_schedule(Name=s["Name"])["Target"]
            if json.loads(target.get("Input") or "{}").get("orderId") in order_ids:
                scheduler.delete_schedule(Name=s["Name"])
                done["timers"] = done.get("timers", 0) + 1
    sns, geo = boto3.client("sns"), boto3.client("location")
    for sub, u in users.items():
        done["notices"] = done.get("notices", 0) + _delete("Notifications", _query("Notifications", "userId", sub), "userId", "ts")
        if u["role"] == "warehouse":
            bundles = _query("Bundles", "warehouseId", sub)
            _delete("Config", [{"pk": f"bundle#{b['bundleId']}"} for b in bundles], "pk")
            for bid in (b["bundleId"] for b in bundles):  # flag_handled entries (FR-6.5)
                done["audit"] = done.get("audit", 0) + _delete("AuditLog", _query("AuditLog", "entityId", bid), "entityId", "ts")
            done["bundles"] = done.get("bundles", 0) + _delete("Bundles", bundles, "warehouseId", "bundleId")
        if u["role"] == "shelter":
            requests = _query("Requests", "shelterId", sub)
            for rid in (r["requestId"] for r in requests):  # flag_handled entries (FR-6.5)
                done["audit"] = done.get("audit", 0) + _delete("AuditLog", _query("AuditLog", "entityId", rid), "entityId", "ts")
            done["requests"] = done.get("requests", 0) + _delete("Requests", requests, "shelterId", "requestId")
        if u["role"] == "volunteer":
            _delete("TripCounters", _query("TripCounters", "volunteerId", sub), "volunteerId", "date")
            try:
                geo.batch_delete_device_position_history(TrackerName=f"{prefix}volunteer-positions", DeviceIds=[sub])
            except Exception:  # never tracked, or no tracker here
                pass
        for arn in u.get("deviceEndpointArns", []):
            sns.delete_endpoint(EndpointArn=arn)
        _delete("Users", [{"userId": k} for k in (sub, phone_key(u["phone"]), email_key(u["email"]))], "userId")
        try:
            cognito.admin_delete_user(UserPoolId=pool, Username=u["email"])
        except ClientError as e:
            if e.response["Error"]["Code"] != "UserNotFoundException":
                raise
        done["logins"] = done.get("logins", 0) + 1
    for p in _people():  # logins a failed seed left without a row
        try:
            cognito.admin_delete_user(UserPoolId=pool, Username=demo_email(base, p["userId"]))
            done["strayLogins"] = done.get("strayLogins", 0) + 1
        except ClientError as e:
            if e.response["Error"]["Code"] != "UserNotFoundException":
                raise
    return done


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    base = os.environ.get("DEMO_EMAIL", "")
    if command not in ("seed", "reset") or "@" not in base:
        sys.exit("usage: DEMO_EMAIL=you@gmail.com [DEMO_PASSWORD=...] uv run python -m warmlink.demo seed|reset")
    if command == "seed":
        print(json.dumps(seed(base, os.environ["DEMO_PASSWORD"])))
    else:
        print(json.dumps(reset(base)))
