"""L3: POST /login and POST /login/new-password (FR-2.4, FR-2.4a).

Phones are resolved to their account on the server, because Cognito signs in only by verified phone (v2). The email
is never sent back, and every failure gets the same error so login can't be used to discover accounts.
"""

import os

import boto3
from botocore.exceptions import ClientError

from warmlink.accounts.identity import load_user, normalize_phone, owner_of, phone_key
from warmlink.shared import api
from warmlink.shared.enums import UserStatus
from warmlink.shared.http import ApiError, api_handler, parse, respond

INVALID = ApiError(401, "invalid_login", "Wrong email, phone or password.")
_cognito = None


def cognito():
    global _cognito
    _cognito = _cognito or boto3.client("cognito-idp")
    return _cognito


def username_for(identifier: str) -> str:
    """Email as typed, or the email of the account that owns this phone. Unknown phones are invalid logins."""
    identifier = identifier.strip()
    if "@" in identifier:
        return identifier.lower()
    owner = owner_of(phone_key(normalize_phone(identifier)))
    user = load_user(owner) if owner else None
    if not user:
        raise INVALID
    if user.status != UserStatus.ACTIVE:
        raise INVALID
    return user.email


def tokens(result: dict) -> api.AuthTokens:
    auth = result["AuthenticationResult"]
    return api.AuthTokens(
        id_token=auth["IdToken"],
        access_token=auth["AccessToken"],
        refresh_token=auth["RefreshToken"],
        expires_in=auth["ExpiresIn"],
    )


def login(body: api.LoginRequest) -> api.AuthTokens | api.NewPasswordChallenge:
    try:
        result = cognito().admin_initiate_auth(
            UserPoolId=os.environ["USER_POOL_ID"],
            ClientId=os.environ["CLIENT_ID"],
            AuthFlow="ADMIN_USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": username_for(body.identifier), "PASSWORD": body.password},
        )
    except ClientError:
        raise INVALID from None
    if result.get("ChallengeName") == "NEW_PASSWORD_REQUIRED":
        return api.NewPasswordChallenge(session=result["Session"])
    if "AuthenticationResult" not in result:
        raise INVALID
    return tokens(result)


def new_password(body: api.NewPasswordRequest) -> api.AuthTokens:
    try:
        username = cognito().admin_get_user(UserPoolId=os.environ["USER_POOL_ID"], Username=username_for(body.identifier))[
            "Username"
        ]
        result = cognito().admin_respond_to_auth_challenge(
            UserPoolId=os.environ["USER_POOL_ID"],
            ClientId=os.environ["CLIENT_ID"],
            ChallengeName="NEW_PASSWORD_REQUIRED",
            Session=body.session,
            ChallengeResponses={"USERNAME": username, "NEW_PASSWORD": body.new_password},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "InvalidPasswordException":
            raise ApiError(400, "weak_password", "Use at least 8 characters with upper and lower case letters and a number.") from None
        raise INVALID from None
    if "AuthenticationResult" not in result:
        raise INVALID
    return tokens(result)


@api_handler
def handler(event: dict) -> dict:
    if event["routeKey"] == "POST /login/new-password":
        return respond(200, new_password(parse(event, api.NewPasswordRequest)))
    return respond(200, login(parse(event, api.LoginRequest)))
