"""DynamoDB access shared by every Lambda. Table names come from TABLE_PREFIX (set by the CDK stack)."""

import json
import os
from decimal import Decimal
from functools import cache

import boto3


@cache
def _resource():
    return boto3.resource("dynamodb")


def table(name: str):
    return _resource().Table(f"{os.environ['TABLE_PREFIX']}{name}")


def all_pages(call, **kwargs) -> list[dict]:
    """Every item of a query or scan, across pages: `all_pages(table("Orders").scan)`."""
    items = []
    while True:
        page = call(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def to_ddb(item: dict) -> dict:
    """boto3's resource API refuses floats; numbers go in as Decimal."""
    return json.loads(json.dumps(item), parse_float=Decimal)


def from_ddb(item: dict) -> dict:
    return json.loads(json.dumps(item, default=_number))


def _number(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")
