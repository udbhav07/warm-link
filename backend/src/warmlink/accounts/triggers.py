"""Cognito triggers (HLD L1, L2).

Public signup is for volunteers only (FR-2.2, FR-2.3). The app client can't write custom:role, so a public signup
can never choose its role: post-confirmation sets it on the server. Claims are written only after the email code is
entered (FR-2.4a), so an unverified signup can't squat someone else's phone or email.
"""

import logging
from datetime import UTC, datetime

import boto3

from warmlink.accounts.identity import create_user, email_key, normalize_phone, owner_of, phone_key
from warmlink.shared.config import ROOT_ADMIN_EMAIL
from warmlink.shared.enums import Role
from warmlink.shared.http import ApiError
from warmlink.shared.models import User

log = logging.getLogger()
log.setLevel(logging.INFO)


def pre_signup(event: dict, context: object) -> dict:
    """L1. Admin-created accounts pass; public signups need a valid Indian mobile and an unclaimed phone/email."""
    if event["triggerSource"] == "PreSignUp_AdminCreateUser":
        return event
    attrs = event["request"]["userAttributes"]
    if "custom:role" in attrs:
        raise Exception("Signup can't choose a role.")
    phone = normalize_phone(attrs.get("phone_number", ""))
    if not phone.startswith("+91") or len(phone) != 13 or phone[3] not in "6789":
        raise Exception("Enter a 10-digit Indian mobile number.")
    if owner_of(phone_key(phone)) or owner_of(email_key(attrs.get("email", ""))):
        raise Exception("This phone number or email is already registered.")
    return event


def post_confirmation(event: dict, context: object) -> dict:
    """L2. Runs after the email code: sets the role, writes the Users row and the phone/email claims."""
    if event["triggerSource"] != "PostConfirmation_ConfirmSignUp":
        return event
    attrs = event["request"]["userAttributes"]
    email = attrs["email"].lower()
    role = Role.ADMIN if email == ROOT_ADMIN_EMAIL else Role.VOLUNTEER
    user = User(
        user_id=attrs["sub"],
        role=role,
        name=attrs.get("name", "").strip() or email.split("@")[0],
        phone=normalize_phone(attrs["phone_number"]),
        email=email,
        created_at=datetime.now(UTC),
    )
    cognito = boto3.client("cognito-idp")
    try:
        create_user(user)
    except ApiError:
        # Someone confirmed the same phone first. Remove this signup so the address can sign up again later.
        cognito.admin_delete_user(UserPoolId=event["userPoolId"], Username=event["userName"])
        raise Exception("This phone number is already registered.") from None
    cognito.admin_update_user_attributes(
        UserPoolId=event["userPoolId"],
        Username=event["userName"],
        UserAttributes=[{"Name": "custom:role", "Value": role.value}],
    )
    log.info("confirmed %s as %s", user.user_id, role)
    return event
