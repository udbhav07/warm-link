"""Demo seed and reset (build step 8): every fixture user can log in, and reset removes only what the demo made."""

import json
from datetime import timedelta

import boto3

from conftest import ASSIGNMENT_NOW
from warmlink.allocation import run as runs
from warmlink.matching import agent2
from warmlink.shared.enums import RunTrigger

from warmlink import demo
from warmlink.shared import db

BASE = "someone@example.com"


def test_seed_then_reset_leaves_only_what_was_there(ddb, monkeypatch):
    pool = boto3.client("cognito-idp").create_user_pool(PoolName="p", Schema=[
        {"Name": "role", "AttributeDataType": "String", "Mutable": True}])["UserPool"]["Id"]
    monkeypatch.setattr(demo, "_env", lambda: (pool, "warmlink-test-"))
    db.table("Users").put_item(Item={"userId": "phone#+910000000000", "ownerId": "someone-else"})  # not the demo's
    sqs = boto3.client("sqs")
    for name in ("allocation", "round1"):
        monkeypatch.setenv(f"{name.upper()}_QUEUE_URL", sqs.create_queue(QueueName=name)["QueueUrl"])
    monkeypatch.setattr(runs, "_sqs", lambda: sqs)

    done = demo.seed(BASE, "Demo-Pass1")
    assert done["logins"] == len(demo._people())
    cognito = boto3.client("cognito-idp")
    w1 = demo.demo_email(BASE, "W1")
    assert w1 == "someone+wl-w1@example.com"
    assert cognito.admin_get_user(UserPoolId=pool, Username=w1)["UserStatus"] == "CONFIRMED"  # no first-login step
    sub = db.table("Users").get_item(Key={"userId": f"email#{w1}"})["Item"]["ownerId"]
    assert {b["warehouseId"] for b in db.table("Bundles").scan()["Items"]} >= {sub}

    run_id = runs.start(RunTrigger.SCHEDULED, ASSIGNMENT_NOW)["runId"]  # the demo's own run, pings and timers
    [m] = sqs.receive_message(QueueUrl=__import__("os").environ["ALLOCATION_QUEUE_URL"])["Messages"]
    body = json.loads(m["Body"])
    runs.run_instance(body["runId"], body["instance"])
    assert agent2.round1(run_id, ASSIGNMENT_NOW + timedelta(hours=1))["pings"] > 0
    assert boto3.client("scheduler").list_schedules()["Schedules"]

    gone = demo.reset(BASE)
    assert gone["orders"] > 0 and gone["pings"] > 0 and gone["timers"] > 0 and gone["runRows"] > 0
    assert gone["logins"] == len(demo._people())
    for table in ("Bundles", "Requests", "Orders", "Pings", "Notifications"):
        assert db.table(table).scan()["Items"] == [], table
    assert [i["userId"] for i in db.table("Users").scan()["Items"]] == ["phone#+910000000000"]
    assert db.table("AgentRuns").scan()["Items"] == [] and db.table("AuditLog").scan()["Items"] == []
    assert boto3.client("scheduler").list_schedules()["Schedules"] == []
    assert db.table("Config").scan()["Items"] == []
    assert cognito.list_users(UserPoolId=pool)["Users"] == []
