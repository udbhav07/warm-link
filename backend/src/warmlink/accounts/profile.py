"""L4: GET/PATCH /me (FR-2.7) and the admin account endpoints (FR-6.1, FR-6.2, FR-6.6, FR-6.7).

Warehouse, Shelter and Admin accounts are created only here, with AdminCreateUser: the role is set on the server and
Cognito emails a temporary password that must be changed at first login (FR-2.4a).
"""

import os
from datetime import UTC, datetime

import boto3
from botocore.exceptions import ClientError
from boto3.dynamodb.conditions import Key

from warmlink.accounts.identity import create_user, load_user, save_profile
from warmlink.shared import api, db, push
from warmlink.shared.config import ROOT_ADMIN_EMAIL
from warmlink.shared.enums import Role, UserStatus
from warmlink.shared.http import ApiError, api_handler, caller, parse, respond
from warmlink.shared.models import User

_cognito = None


def cognito():
    global _cognito
    _cognito = _cognito or boto3.client("cognito-idp")
    return _cognito


def me_view(user: User) -> api.MeView:
    return api.MeView(
        user_id=user.user_id, role=user.role, name=user.name, phone=user.phone, email=user.email,
        volunteer=user.volunteer, place=user.place,
    )


def admin_view(user: User) -> api.AdminUserView:
    return api.AdminUserView(**me_view(user).model_dump(), status=user.status, state=user.state, district=user.district)


def patch_me(user: User, body: api.PatchMeRequest) -> User:
    changes = body.model_dump(exclude_unset=True)
    if "volunteer" in changes and user.role != Role.VOLUNTEER:
        raise ApiError(403, "not_allowed", "Only volunteers have a volunteer profile.")
    if "place" in changes and user.role not in (Role.WAREHOUSE, Role.SHELTER):
        raise ApiError(403, "not_allowed", "Only warehouses and shelters have a place profile.")
    if body.volunteer and user.volunteer:
        # The Available toggle has its own endpoint (FR-3.0); a profile edit keeps its current value.
        body.volunteer.available = user.volunteer.available
    updated = user.model_copy(update={k: getattr(body, k) for k in changes})
    User.model_validate(updated.model_dump())  # re-check the row invariants after the change
    save_profile(updated, old_phone=user.phone)
    return updated


def set_availability(user: User, body: api.AvailabilityRequest) -> User:
    if user.volunteer is None:
        raise ApiError(409, "no_profile", "Save your volunteer profile first.")
    try:  # only this one field, so it can't undo a profile edit or an admin deactivation made meanwhile
        db.table("Users").update_item(
            Key={"userId": user.user_id}, UpdateExpression="SET volunteer.available = :a",
            ConditionExpression="#s = :active AND attribute_exists(volunteer)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":a": body.available, ":active": UserStatus.ACTIVE.value},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(403, "not_active", "This account is not active.") from None
        raise
    return user.model_copy(update={"volunteer": user.volunteer.model_copy(update={"available": body.available})})


def create_account(body: api.CreateAccountRequest) -> User:
    email = body.email.lower()
    try:
        created = cognito().admin_create_user(
            UserPoolId=os.environ["USER_POOL_ID"],
            Username=email,
            UserAttributes=[
                {"Name": "email", "Value": email},
                {"Name": "email_verified", "Value": "true"},
                {"Name": "name", "Value": body.name},
                {"Name": "phone_number", "Value": body.phone},
                {"Name": "custom:role", "Value": body.role.value},
            ],
            DesiredDeliveryMediums=["EMAIL"],
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "UsernameExistsException":
            raise ApiError(409, "conflict", "This phone number or email is already registered.") from None
        raise
    sub = next(a["Value"] for a in created["User"]["Attributes"] if a["Name"] == "sub")
    try:
        user = User(
            user_id=sub, role=body.role, name=body.name, phone=body.phone, email=email, state=body.state,
            district=body.district, place=body.place, created_at=datetime.now(UTC),
        )
        create_user(user)
    except Exception:
        # Keep Cognito and the Users table in step: no login without a row.
        cognito().admin_delete_user(UserPoolId=os.environ["USER_POOL_ID"], Username=email)
        raise
    return user


def list_users(event: dict) -> list[User]:
    params = event.get("queryStringParameters") or {}
    users = db.table("Users")
    if params.get("role"):
        cond = Key("role").eq(params["role"])
        if params.get("district"):
            cond &= Key("district").eq(params["district"])
        if params["role"] in (Role.WAREHOUSE, Role.SHELTER):
            items = _all(users.query, IndexName="byRoleDistrict", KeyConditionExpression=cond)
        else:
            # Volunteers and admins have no district, so they are not in the byRoleDistrict index.
            items = [i for i in _all(users.scan) if i.get("role") == params["role"]]
    else:
        # shortcut: full scan is fine for hackathon-sized data; add a byRole index before real use.
        items = [i for i in _all(users.scan) if "role" in i]  # skips phone#/email# claim rows
        if params.get("district"):
            items = [i for i in items if i.get("district") == params["district"]]
    return [User.model_validate(db.from_ddb(i)) for i in items]


def _all(call, **kwargs) -> list[dict]:
    items = []
    while True:
        page = call(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def deactivate(user_id: str) -> User:
    user = load_user(user_id)
    if not user:
        raise ApiError(404, "not_found", "No such user.")
    if user.email == ROOT_ADMIN_EMAIL:
        raise ApiError(403, "not_allowed", "The root admin can't be deactivated.")
    user = user.model_copy(update={"status": UserStatus.DEACTIVATED})
    db.table("Users").update_item(
        Key={"userId": user_id}, UpdateExpression="SET #s = :s",
        ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":s": UserStatus.DEACTIVATED.value},
    )
    # By the Cognito username (the sub, which is our userId), so it still works if the email was changed in Cognito.
    cognito().admin_disable_user(UserPoolId=os.environ["USER_POOL_ID"], Username=user_id)
    cognito().admin_user_global_sign_out(UserPoolId=os.environ["USER_POOL_ID"], Username=user_id)
    return user


@api_handler
def handler(event: dict) -> dict:
    route = event["routeKey"]
    if route == "GET /me":
        return respond(200, me_view(caller(event)))
    if route == "PATCH /me":
        return respond(200, me_view(patch_me(caller(event), parse(event, api.PatchMeRequest))))
    if route == "POST /me/device":
        push.register(caller(event).user_id, parse(event, api.DeviceRequest).token)
        return respond(204, None)
    if route == "PATCH /me/availability":
        return respond(200, me_view(set_availability(caller(event, Role.VOLUNTEER), parse(event, api.AvailabilityRequest))))
    caller(event, Role.ADMIN)
    if route == "GET /admin/users":
        return respond(200, api.AdminUserList(users=[admin_view(u) for u in list_users(event)]))
    if route == "POST /admin/users":
        return respond(201, admin_view(create_account(parse(event, api.CreateAccountRequest))))
    if route == "POST /admin/users/{id}/deactivate":
        return respond(200, admin_view(deactivate(event["pathParameters"]["id"])))
    if route == "POST /admin/agents/{agent}/run":
        return respond(202, run_agent(api.RunAgentRequest(agent=event["pathParameters"]["agent"])))
    raise ApiError(404, "not_found", "No such route.")


def run_agent(body: api.RunAgentRequest) -> dict:
    """FR-6.4: starts the run asynchronously; the run itself takes the lock and may report "locked" in its logs."""
    if body.agent != "agent1":
        raise ApiError(400, "not_available", f"{body.agent} can't be run yet.")
    boto3.client("lambda").invoke(
        FunctionName=os.environ["ALLOCATION_START_FUNCTION"], InvocationType="Event", Payload=b'{"trigger": "manual"}'
    )
    return {"agent": body.agent, "started": True}
