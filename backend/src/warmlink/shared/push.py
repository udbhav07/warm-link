"""Push notices to the phone app (FR-9.4, plan §2.3): SNS platform endpoints for Firebase (FCM HTTP v1).

Best effort: the in-app Notifications row is the record; a failed push is logged and never fails the caller.
"""

import json
import logging
import os

from functools import cache

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from warmlink.shared import db

log = logging.getLogger()


@cache
def _sns():
    # Short timeouts: a slow SNS must not stall the accept processor (30 s) or Agent-2's ping loop.
    return boto3.client("sns", config=Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 2, "mode": "standard"}))


MAX_DEVICES = 5  # an account's phones; the oldest drops off, so one user can't make every notice fan out without end


def register(user_id: str, token: str) -> str:
    """The phone's FCM token -> an SNS endpoint on the user's row. Same token, same endpoint (SNS is idempotent).
    The endpoint records its owner, so a phone that changes accounts stops getting the old account's notices."""
    sns = _sns()
    arn = sns.create_platform_endpoint(PlatformApplicationArn=os.environ["PUSH_APP_ARN"], Token=token)["EndpointArn"]
    sns.set_endpoint_attributes(EndpointArn=arn, Attributes={"Enabled": "true", "CustomUserData": user_id})
    for _attempt in range(3):
        row = db.table("Users").get_item(Key={"userId": user_id}, ConsistentRead=True).get("Item")
        if not row:
            return arn
        old = row.get("deviceEndpointArns", [])
        if arn in old:
            return arn
        new = [*old, arn][-MAX_DEVICES:]
        try:
            db.table("Users").update_item(
                Key={"userId": user_id}, UpdateExpression="SET deviceEndpointArns = :new",
                ConditionExpression="attribute_not_exists(deviceEndpointArns) OR deviceEndpointArns = :old" if not old
                else "deviceEndpointArns = :old",
                ExpressionAttributeValues={":new": new, ":old": old},
            )
            return arn
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise  # the list changed meanwhile: read again
    return arn


def send(user_id: str, text: str, data: dict[str, str] | None = None) -> int:
    try:  # callers have already committed their write; a push problem must never surface to them
        return _send(user_id, text, data)
    except Exception:
        log.warning("push to %s failed", user_id, exc_info=True)
        return 0


def _send(user_id: str, text: str, data: dict[str, str] | None) -> int:
    item = db.table("Users").get_item(Key={"userId": user_id}, ProjectionExpression="deviceEndpointArns, #s",
                                      ExpressionAttributeNames={"#s": "status"}).get("Item") or {}
    if item.get("status") != "active":
        return 0  # a deactivated account gets nothing
    sent = 0
    for arn in item.get("deviceEndpointArns", [])[-MAX_DEVICES:]:
        message = {"fcmV1Message": {"message": {
            "notification": {"title": "Warm Link", "body": text},
            "android": {"priority": "high"},
            "data": {k: str(v) for k, v in (data or {}).items()},
        }}}
        try:
            owner = _sns().get_endpoint_attributes(EndpointArn=arn)["Attributes"].get("CustomUserData")
            if owner != user_id:  # the phone has since registered for another account
                _forget(user_id, item["deviceEndpointArns"], arn)
                continue
            _sns().publish(TargetArn=arn, MessageStructure="json", Message=json.dumps({"GCM": json.dumps(message), "default": text}))
            sent += 1
        except ClientError as e:
            if e.response["Error"]["Code"] in ("EndpointDisabled", "NotFound"):  # uninstalled, token rotated, or deleted
                _forget(user_id, item["deviceEndpointArns"], arn)
            else:
                log.warning("push to %s failed", user_id, exc_info=True)
        except Exception:
            log.warning("push to %s failed", user_id, exc_info=True)
    return sent


def _forget(user_id: str, arns: list[str], arn: str) -> None:
    try:
        db.table("Users").update_item(
            Key={"userId": user_id}, UpdateExpression=f"REMOVE deviceEndpointArns[{arns.index(arn)}]",
            ConditionExpression=f"deviceEndpointArns[{arns.index(arn)}] = :arn", ExpressionAttributeValues={":arn": arn},
        )
    except ClientError:
        pass  # the list changed meanwhile; the next failed send tries again
