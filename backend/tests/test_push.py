"""Push notices (FR-9.4): device registration, sending on every notice, forgetting dead endpoints."""

import json

import boto3
import pytest

from warmlink.delivery.orders import notify
from warmlink.shared import db, push
from conftest import ASSIGNMENT_NOW

TOKEN = "fcm-token-" + "x" * 40


@pytest.fixture
def app_arn(seeded, monkeypatch):
    sns = boto3.client("sns", region_name="ap-south-1")
    arn = sns.create_platform_application(Name="warmlink-test-android", Platform="GCM",
                                          Attributes={"PlatformCredential": "{}"})["PlatformApplicationArn"]
    monkeypatch.setenv("PUSH_APP_ARN", arn)
    return arn


def vid() -> str:
    return next(i["userId"] for i in db.table("Users").scan()["Items"] if i.get("role") == "volunteer")


def arns(uid: str) -> list[str]:
    return db.table("Users").get_item(Key={"userId": uid})["Item"].get("deviceEndpointArns", [])


def test_registering_twice_keeps_one_endpoint(app_arn):
    v = vid()
    a = push.register(v, TOKEN)
    assert push.register(v, TOKEN) == a and arns(v) == [a]


def test_every_notice_is_also_pushed(app_arn, monkeypatch):
    v = vid()
    push.register(v, TOKEN)
    sent = []
    real = push._sns()
    rec = type("Rec", (), {"publish": lambda self, **k: sent.append(k) or real.publish(**k),
                           "__getattr__": lambda self, name: getattr(real, name)})()
    monkeypatch.setattr(push, "_sns", lambda: rec)
    notify(v, "order_expired", "Delivery X expired.", "X", ASSIGNMENT_NOW)
    [m] = sent
    gcm = json.loads(json.loads(m["Message"])["GCM"])["fcmV1Message"]["message"]
    assert gcm["notification"]["body"] == "Delivery X expired." and gcm["data"] == {"type": "order_expired", "orderId": "X"}
    assert m["MessageStructure"] == "json"


def test_a_user_without_a_phone_app_gets_no_push_and_no_error(app_arn):
    assert push.send(vid(), "hello") == 0


def test_a_disabled_endpoint_is_forgotten(app_arn):
    v = vid()
    a = push.register(v, TOKEN)
    boto3.client("sns", region_name="ap-south-1").set_endpoint_attributes(EndpointArn=a, Attributes={"Enabled": "false"})
    assert push.send(v, "hello") == 0
    assert arns(v) == []


def test_a_phone_that_changes_accounts_stops_getting_the_old_ones_notices(app_arn):
    vols = [i["userId"] for i in db.table("Users").scan()["Items"] if i.get("role") == "volunteer"][:2]
    push.register(vols[0], TOKEN)
    push.register(vols[1], TOKEN)  # same phone, now the other account
    assert push.send(vols[0], "for the old account") == 0 and arns(vols[0]) == []
    assert push.send(vols[1], "for the new account") == 1


def test_an_account_keeps_at_most_five_phones(app_arn):
    v = vid()
    made = [push.register(v, f"{TOKEN}-{n}") for n in range(7)]
    assert arns(v) == made[-push.MAX_DEVICES:]


def test_a_deactivated_account_gets_no_push(app_arn):
    v = vid()
    push.register(v, TOKEN)
    db.table("Users").update_item(Key={"userId": v}, UpdateExpression="SET #s = :d",
                                  ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":d": "deactivated"})
    assert push.send(v, "hello") == 0


def test_a_push_problem_never_reaches_the_caller(app_arn, monkeypatch):
    monkeypatch.setattr(push.db, "table", lambda name: (_ for _ in ()).throw(RuntimeError("throttled")))
    assert push.send("anyone", "hello") == 0
