import json
from datetime import datetime
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from warmlink.shared import db
from warmlink.shared.models import Bundle, Request, User
from warmlink.shared.tables import TABLES


@pytest.fixture
def ddb(monkeypatch):
    """Fake AWS with every table from shared/tables.py, as the CDK stack creates them."""
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("TABLE_PREFIX", "warmlink-test-")
    monkeypatch.setenv("TIMER_PREFIX", "warmlink-test-r-")  # round timers (matching/timers.py) go to moto's Scheduler
    monkeypatch.setenv("AGENT3_ARN", "arn:aws:lambda:ap-south-1:123456789012:function:warmlink-test-Agent3")
    monkeypatch.setenv("SCHEDULER_ROLE_ARN", "arn:aws:iam::123456789012:role/warmlink-test-timers")
    with mock_aws():
        db._resource.cache_clear()
        client = boto3.client("dynamodb")
        for t in TABLES:
            keys = [t.pk, t.sk, *(k for i in t.indexes for k in (i.pk, i.sk))]
            schema = lambda pk, sk: [{"AttributeName": pk, "KeyType": "HASH"}] + ([{"AttributeName": sk, "KeyType": "RANGE"}] if sk else [])
            args = dict(
                TableName=f"warmlink-test-{t.name}",
                KeySchema=schema(t.pk, t.sk),
                AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in dict.fromkeys(k for k in keys if k)],
                BillingMode="PAY_PER_REQUEST",
            )
            if t.indexes:
                args["GlobalSecondaryIndexes"] = [
                    {"IndexName": i.name, "KeySchema": schema(i.pk, i.sk), "Projection": {"ProjectionType": "ALL"}} for i in t.indexes
                ]
            client.create_table(**args)
        yield client


ASSIGNMENT = json.loads((Path(__file__).parent / "fixtures" / "assignment" / "seed.json").read_text())
ASSIGNMENT_NOW = datetime.fromisoformat(ASSIGNMENT["runAt"])


@pytest.fixture
def seeded(ddb):
    """The Assignment fixture loaded into the tables."""
    for kind in ("warehouses", "shelters", "volunteers"):
        for u in ASSIGNMENT[kind]:
            db.table("Users").put_item(Item=db.to_ddb(User.model_validate(u).to_item()))
    for b in ASSIGNMENT["bundles"]:
        db.table("Bundles").put_item(Item=db.to_ddb(Bundle.model_validate(b).to_item()))
    for r in ASSIGNMENT["requests"]:
        db.table("Requests").put_item(Item=db.to_ddb(Request.model_validate(r).to_item()))


@pytest.fixture
def queues(seeded, monkeypatch):
    sqs = boto3.client("sqs", region_name="ap-south-1")
    urls = {name: sqs.create_queue(QueueName=name)["QueueUrl"] for name in ("allocation", "round1")}
    urls["accepts"] = sqs.create_queue(QueueName="accepts.fifo", Attributes={"FifoQueue": "true"})["QueueUrl"]
    monkeypatch.setenv("ACCEPTS_QUEUE_URL", urls["accepts"])
    monkeypatch.setenv("ALLOCATION_QUEUE_URL", urls["allocation"])
    monkeypatch.setenv("ROUND1_QUEUE_URL", urls["round1"])
    from warmlink.allocation import run as runs

    monkeypatch.setattr(runs, "_sqs", lambda: sqs)

    def drain(name):
        msgs = sqs.receive_message(QueueUrl=urls[name], MaxNumberOfMessages=10).get("Messages", [])
        for m in msgs:
            sqs.delete_message(QueueUrl=urls[name], ReceiptHandle=m["ReceiptHandle"])
        return [json.loads(m["Body"]) for m in msgs]

    return drain
