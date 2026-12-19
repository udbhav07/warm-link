import boto3
import pytest
from moto import mock_aws

from warmlink.shared import db
from warmlink.shared.tables import TABLES


@pytest.fixture
def ddb(monkeypatch):
    """Fake AWS with every table from shared/tables.py, as the CDK stack creates them."""
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("TABLE_PREFIX", "warmlink-test-")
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
