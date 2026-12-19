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
    monkeypatch.setattr(push, "_sns", lambda: type("Rec", (), {"publish": lambda self, **k: sent.append(k) or real.publish(**k)})())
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
