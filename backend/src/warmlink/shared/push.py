"""Push notices to the phone app (FR-9.4, plan §2.3): SNS platform endpoints for Firebase (FCM HTTP v1).

Best effort: the in-app Notifications row is the record; a failed push is logged and never fails the caller.
"""

import json
import logging
import os

import boto3
from botocore.exceptions import ClientError

from warmlink.shared import db

log = logging.getLogger()


def _sns():
    return boto3.client("sns")


def register(user_id: str, token: str) -> str:
    """The phone's FCM token -> an SNS endpoint on the user's row. Same token, same endpoint (SNS is idempotent)."""
    sns = _sns()
    arn = sns.create_platform_endpoint(PlatformApplicationArn=os.environ["PUSH_APP_ARN"], Token=token)["EndpointArn"]
    sns.set_endpoint_attributes(EndpointArn=arn, Attributes={"Enabled": "true"})  # FCM may have disabled it earlier
    try:
        db.table("Users").update_item(
            Key={"userId": user_id},
            UpdateExpression="SET deviceEndpointArns = list_append(if_not_exists(deviceEndpointArns, :none), :one)",
            ConditionExpression="attribute_exists(userId) AND NOT contains(deviceEndpointArns, :arn)",
            ExpressionAttributeValues={":none": [], ":one": [arn], ":arn": arn},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    # shortcut: a phone shared by two accounts keeps both endpoints until one goes stale; add logout cleanup if needed.
    return arn


def send(user_id: str, text: str, data: dict[str, str] | None = None) -> int:
    item = db.table("Users").get_item(Key={"userId": user_id}, ProjectionExpression="deviceEndpointArns").get("Item") or {}
    sent = 0
    for arn in item.get("deviceEndpointArns", []):
        message = {"fcmV1Message": {"message": {
            "notification": {"title": "Warm Link", "body": text},
            "android": {"priority": "high"},
            "data": {k: str(v) for k, v in (data or {}).items()},
        }}}
        try:
            _sns().publish(TargetArn=arn, MessageStructure="json", Message=json.dumps({"GCM": json.dumps(message), "default": text}))
            sent += 1
        except ClientError as e:
            if e.response["Error"]["Code"] == "EndpointDisabled":  # app uninstalled or token rotated: forget it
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
