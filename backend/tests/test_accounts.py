"""Accounts module (HLD L1 to L4) against moto's Cognito and DynamoDB. Plan §7 rows: signup roles, login, accounts."""

import json

import boto3
import pytest
from moto import mock_aws

from warmlink.accounts import login, profile, triggers
from warmlink.shared import db
from warmlink.shared.config import ROOT_ADMIN_EMAIL

PASSWORD = "Winter2026x"
SHELTER_PLACE = {"orgName": "Begumpet Night Shelter", "address": "Begumpet, Hyderabad", "point": {"lat": 17.44, "lng": 78.46}}
PROFILE = {
    "stayLocations": [{"label": "Home", "point": {"lat": 17.43, "lng": 78.44}}],
    "carryCapacityKg": 8,
    "maxTripKm": 10,
    "maxStayToWarehouseKm": 6,
    "tripsPerDay": 2,
}


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("TABLE_PREFIX", "warmlink-test-")
    with mock_aws():
        db._resource.cache_clear()
        login._cognito = profile._cognito = None
        boto3.client("dynamodb").create_table(
            TableName="warmlink-test-Users",
            KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("userId", "role", "district")],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "byRoleDistrict",
                    "KeySchema": [{"AttributeName": "role", "KeyType": "HASH"}, {"AttributeName": "district", "KeyType": "RANGE"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        idp = boto3.client("cognito-idp")
        pool = idp.create_user_pool(
            PoolName="test",
            UsernameAttributes=["email"],
            Policies={"PasswordPolicy": {"MinimumLength": 8, "RequireUppercase": True, "RequireLowercase": True, "RequireNumbers": True, "RequireSymbols": False}},
            Schema=[{"Name": "role", "AttributeDataType": "String", "Mutable": True}],
        )["UserPool"]["Id"]
        client = idp.create_user_pool_client(UserPoolId=pool, ClientName="app", ExplicitAuthFlows=["ADMIN_USER_PASSWORD_AUTH"])
        monkeypatch.setenv("USER_POOL_ID", pool)
        monkeypatch.setenv("CLIENT_ID", client["UserPoolClient"]["ClientId"])
        yield idp


def signup(idp, email: str, phone: str) -> dict:
    """Public signup, email code entered, then the post-confirmation trigger, as Cognito would run it."""
    import os

    attrs = {"email": email, "phone_number": phone, "name": "Asha"}
    triggers.pre_signup({"triggerSource": "PreSignUp_SignUp", "request": {"userAttributes": attrs}}, None)
    idp.sign_up(
        ClientId=os.environ["CLIENT_ID"],
        Username=email,
        Password=PASSWORD,
        UserAttributes=[{"Name": k, "Value": v} for k, v in attrs.items()],
    )
    idp.admin_confirm_sign_up(UserPoolId=os.environ["USER_POOL_ID"], Username=email)
    user = idp.admin_get_user(UserPoolId=os.environ["USER_POOL_ID"], Username=email)
    full = {a["Name"]: a["Value"] for a in user["UserAttributes"]}
    event = {
        "triggerSource": "PostConfirmation_ConfirmSignUp",
        "userPoolId": os.environ["USER_POOL_ID"],
        "userName": user["Username"],
        "request": {"userAttributes": full},
    }
    triggers.post_confirmation(event, None)
    return full


def http(route: str, body: dict | None = None, sub: str | None = None, path: dict | None = None, query: dict | None = None) -> dict:
    event = {"routeKey": route, "body": json.dumps(body) if body is not None else None, "pathParameters": path, "queryStringParameters": query}
    if sub:
        event["requestContext"] = {"authorizer": {"jwt": {"claims": {"sub": sub}}}}
    handler = login.handler if route.startswith("POST /login") else profile.handler
    response = handler(event, None)
    return {"status": response["statusCode"], "body": json.loads(response["body"] or "null")}


def make_admin(idp) -> str:
    return signup(idp, ROOT_ADMIN_EMAIL, "+919000000001")["sub"]


# ---------------------------------------------------------------- signup roles (FR-2.2, FR-2.3)


def test_public_signup_becomes_volunteer(aws):
    sub = signup(aws, "asha@example.com", "+919876543210")["sub"]
    assert http("GET /me", sub=sub)["body"]["role"] == "volunteer"
    attrs = aws.admin_get_user(UserPoolId=__import__("os").environ["USER_POOL_ID"], Username="asha@example.com")["UserAttributes"]
    assert {"Name": "custom:role", "Value": "volunteer"} in attrs


def test_root_admin_email_becomes_admin(aws):
    assert http("GET /me", sub=make_admin(aws))["body"]["role"] == "admin"


def test_signup_cannot_choose_a_role(aws):
    with pytest.raises(Exception, match="role"):
        attrs = {"email": "x@example.com", "phone_number": "+919876543210", "custom:role": "admin"}
        triggers.pre_signup({"triggerSource": "PreSignUp_SignUp", "request": {"userAttributes": attrs}}, None)


@pytest.mark.parametrize("phone", ["+14155550100", "+915876543210", "12345"])
def test_signup_needs_an_indian_mobile(aws, phone):
    with pytest.raises(Exception, match="mobile"):
        triggers.pre_signup({"triggerSource": "PreSignUp_SignUp", "request": {"userAttributes": {"email": "x@example.com", "phone_number": phone}}}, None)


def test_claimed_phone_is_refused_at_signup(aws):
    signup(aws, "asha@example.com", "+919876543210")
    with pytest.raises(Exception, match="already registered"):
        signup(aws, "ravi@example.com", "+919876543210")


def test_unverified_signup_does_not_claim_the_phone(aws):
    import os

    aws.sign_up(ClientId=os.environ["CLIENT_ID"], Username="squat@example.com", Password=PASSWORD,
                UserAttributes=[{"Name": "phone_number", "Value": "+919876543210"}, {"Name": "email", "Value": "squat@example.com"}])
    signup(aws, "asha@example.com", "+919876543210")  # the real owner still gets it


# ---------------------------------------------------------------- login (FR-2.4)


def test_login_by_email_or_phone_returns_tokens_and_no_email(aws):
    signup(aws, "asha@example.com", "+919876543210")
    for identifier in ("asha@example.com", "98765 43210", "+919876543210"):
        r = http("POST /login", {"identifier": identifier, "password": PASSWORD})
        assert r["status"] == 200 and r["body"]["kind"] == "tokens"
        assert "asha@example.com" not in json.dumps(r["body"])


def test_every_login_failure_looks_the_same(aws):
    signup(aws, "asha@example.com", "+919876543210")
    failures = [
        {"identifier": "asha@example.com", "password": "WrongPass99"},
        {"identifier": "nobody@example.com", "password": PASSWORD},
        {"identifier": "+919999999999", "password": PASSWORD},
    ]
    results = [http("POST /login", body) for body in failures]
    assert {r["status"] for r in results} == {401}
    assert len({json.dumps(r["body"]) for r in results}) == 1


def test_admin_created_account_must_set_password_at_first_login(aws):
    import os

    admin = make_admin(aws)
    created = http("POST /admin/users", {"role": "shelter", "name": "Meena", "phone": "+919811111111", "email": "s1@example.com",
                                          "state": "Telangana", "district": "Hyderabad", "place": SHELTER_PLACE}, sub=admin)
    assert created["status"] == 201 and created["body"]["role"] == "shelter"
    aws.admin_set_user_password(UserPoolId=os.environ["USER_POOL_ID"], Username="s1@example.com", Password="TempPass1", Permanent=False)

    first = http("POST /login", {"identifier": "+919811111111", "password": "TempPass1"})
    assert first["body"]["kind"] == "new_password_required"
    done = http("POST /login/new-password", {"identifier": "s1@example.com", "session": first["body"]["session"], "newPassword": "MyOwnPass9"})
    assert done["status"] == 200 and done["body"]["kind"] == "tokens"
    assert http("POST /login", {"identifier": "s1@example.com", "password": "MyOwnPass9"})["body"]["kind"] == "tokens"


# ---------------------------------------------------------------- profile (FR-2.7, FR-3.1)


def test_volunteer_saves_profile_and_toggle_survives_edits(aws):
    sub = signup(aws, "asha@example.com", "+919876543210")["sub"]
    r = http("PATCH /me", {"volunteer": PROFILE | {"available": False}}, sub=sub)
    assert r["status"] == 200 and r["body"]["volunteer"]["tripsPerDay"] == 2
    db.table("Users").update_item(Key={"userId": sub}, UpdateExpression="SET volunteer.available = :f", ExpressionAttributeValues={":f": False})
    r = http("PATCH /me", {"volunteer": PROFILE | {"tripsPerDay": 3}}, sub=sub)
    assert r["body"]["volunteer"] == PROFILE | {"tripsPerDay": 3, "available": False}


def test_phone_change_moves_the_claim(aws):
    a = signup(aws, "asha@example.com", "+919876543210")["sub"]
    b = signup(aws, "ravi@example.com", "+919812345678")["sub"]
    assert http("PATCH /me", {"phone": "+919812345678"}, sub=a)["status"] == 409  # taken by Ravi
    assert http("PATCH /me", {"phone": "+919700000000"}, sub=a)["status"] == 200
    assert http("POST /login", {"identifier": "9700000000", "password": PASSWORD})["body"]["kind"] == "tokens"
    assert http("PATCH /me", {"phone": "+919876543210"}, sub=b)["status"] == 200  # Asha's old number is free again


def test_non_volunteer_cannot_set_a_volunteer_profile(aws):
    assert http("PATCH /me", {"volunteer": PROFILE}, sub=make_admin(aws))["status"] == 403


def test_unknown_fields_are_refused(aws):
    sub = signup(aws, "asha@example.com", "+919876543210")["sub"]
    r = http("PATCH /me", {"role": "admin"}, sub=sub)
    assert r["status"] == 400 and r["body"]["code"] == "invalid_request"


# ---------------------------------------------------------------- admin (FR-6.1, FR-6.6, FR-6.7)


def test_only_admins_reach_admin_endpoints(aws):
    vol = signup(aws, "asha@example.com", "+919876543210")["sub"]
    body = {"role": "admin", "name": "X", "phone": "+919822222222", "email": "x@example.com"}
    assert http("POST /admin/users", body, sub=vol)["status"] == 403
    assert http("GET /admin/users", sub=vol)["status"] == 403


def test_warehouse_needs_its_place_fields(aws):
    admin = make_admin(aws)
    r = http("POST /admin/users", {"role": "warehouse", "name": "W", "phone": "+919833333333", "email": "w@example.com"}, sub=admin)
    assert r["status"] == 400
    assert http("GET /admin/users", sub=admin, query={"role": "warehouse"})["body"]["users"] == []  # nothing half-created


def test_admin_lists_and_deactivates_but_not_root(aws):
    admin = make_admin(aws)
    vol = signup(aws, "asha@example.com", "+919876543210")["sub"]
    assert {u["role"] for u in http("GET /admin/users", sub=admin)["body"]["users"]} == {"admin", "volunteer"}
    assert http(f"POST /admin/users/{{id}}/deactivate", sub=admin, path={"id": admin})["status"] == 403
    assert http("POST /admin/users/{id}/deactivate", sub=admin, path={"id": vol})["body"]["status"] == "deactivated"
    assert http("GET /me", sub=vol)["status"] == 403
    assert http("POST /login", {"identifier": "9876543210", "password": PASSWORD})["status"] == 401
