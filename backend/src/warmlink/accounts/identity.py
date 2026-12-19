"""Phone and email uniqueness (plan §3 Users). GSIs can't enforce uniqueness, so each account owns two claim rows
in the Users table, `phone#<+91...>` and `email#<address>`, written in the same transaction as the user row.
"""

import re

from botocore.exceptions import ClientError

from warmlink.shared import db
from warmlink.shared.enums import UserStatus
from warmlink.shared.http import ApiError
from warmlink.shared.models import User


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"[\s\-()]", "", raw)
    if re.fullmatch(r"\d{10}", digits):
        return "+91" + digits
    if re.fullmatch(r"91\d{10}", digits):
        return "+" + digits
    return digits


def phone_key(phone: str) -> str:
    return f"phone#{phone}"


def email_key(email: str) -> str:
    return f"email#{email.lower()}"


def owner_of(claim_key: str) -> str | None:
    item = db.table("Users").get_item(Key={"userId": claim_key}).get("Item")
    return item["ownerId"] if item else None


def load_user(user_id: str) -> User | None:
    item = db.table("Users").get_item(Key={"userId": user_id}).get("Item")
    return User.model_validate(db.from_ddb(item)) if item else None


def create_user(user: User) -> None:
    """Write the user row and both claims, all or nothing. Raises 409 if the phone or email is taken."""
    name = db.table("Users").name
    new = "attribute_not_exists(userId)"
    items = [
        db.to_ddb(user.to_item()),
        {"userId": phone_key(user.phone), "ownerId": user.user_id},
        {"userId": email_key(user.email), "ownerId": user.user_id},
    ]
    try:
        db.table("Users").meta.client.transact_write_items(
            TransactItems=[{"Put": {"TableName": name, "Item": item, "ConditionExpression": new}} for item in items]
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "TransactionCanceledException":
            raise ApiError(409, "conflict", "This phone number or email is already registered.") from None
        raise


def save_profile(user: User, old_phone: str) -> None:
    """Update a user row; a phone change moves the phone claim in the same transaction."""
    name = db.table("Users").name
    # Only over an active row: an admin deactivation that lands first must not be written back as active. And the
    # Available toggle (its own endpoint) must still be what this save copied, or the save would undo it.
    # The device list too: a phone registering meanwhile must not be dropped by this full-row write.
    cond = "#s = :active AND (attribute_not_exists(deviceEndpointArns) OR deviceEndpointArns = :arns)"
    values = {":active": UserStatus.ACTIVE.value, ":arns": user.device_endpoint_arns}
    if user.volunteer:
        cond += " AND (attribute_not_exists(volunteer) OR volunteer.available = :seen)"
        values[":seen"] = user.volunteer.available
    ops = [
        {
            "Put": {
                "TableName": name,
                "Item": db.to_ddb(user.to_item()),
                "ConditionExpression": cond,
                "ExpressionAttributeNames": {"#s": "status"},
                "ExpressionAttributeValues": values,
            }
        }
    ]
    if user.phone != old_phone:
        ops += [
            {
                "Delete": {
                    "TableName": name,
                    "Key": {"userId": phone_key(old_phone)},
                    "ConditionExpression": "ownerId = :me",
                    "ExpressionAttributeValues": {":me": user.user_id},
                }
            },
            {
                "Put": {
                    "TableName": name,
                    "Item": {"userId": phone_key(user.phone), "ownerId": user.user_id},
                    "ConditionExpression": "attribute_not_exists(userId)",
                }
            },
        ]
    try:
        db.table("Users").meta.client.transact_write_items(TransactItems=ops)
    except ClientError as e:
        if e.response["Error"]["Code"] == "TransactionCanceledException":
            reasons = e.response.get("CancellationReasons") or []
            codes = [r.get("Code") for r in reasons]
            if codes and codes[0] in ("ConditionalCheckFailed", "TransactionConflict"):
                row = db.table("Users").get_item(Key={"userId": user.user_id}, ConsistentRead=True).get("Item") or {}
                if row.get("status") == UserStatus.ACTIVE.value:
                    raise ApiError(409, "changed", "Your profile changed meanwhile. Please save again.") from None
                raise ApiError(403, "deactivated", "This account has been deactivated.") from None
            if "ConditionalCheckFailed" in codes[1:]:
                raise ApiError(409, "conflict", "This phone number is already registered.") from None
            raise ApiError(409, "changed", "Your profile changed meanwhile. Please save again.") from None
        raise
