"""Warm Link stack. Tables follow plan §3; SSM defaults come from warmlink.shared.config (plan §2.5)."""

import json

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from warmlink.shared.config import DEFAULTS, param_path
from warmlink.shared.tables import TABLES
from warmlink_infra.bundle import lambda_asset

# Origins the app is served from: Vite dev server, and the Capacitor Android WebView (iOS would need capacitor://,
# which API Gateway rejects; add an https scheme there if iOS ever ships).
APP_ORIGINS = ["http://localhost:5173", "https://localhost"]

S = ddb.AttributeType.STRING
N = ddb.AttributeType.NUMBER


def key(name: str, type_: ddb.AttributeType = S) -> ddb.Attribute:
    return ddb.Attribute(name=name, type=type_)


def gsi(name: str, pk: str, sk: str | None = None) -> ddb.GlobalSecondaryIndexPropsV2:
    return ddb.GlobalSecondaryIndexPropsV2(index_name=name, partition_key=key(pk), sort_key=key(sk) if sk else None)


class WarmLinkStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, env_name: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        removal = RemovalPolicy.RETAIN if env_name == "demo" else RemovalPolicy.DESTROY

        def table(name: str, pk: str, sk: str | None = None, *, gsis=(), ttl: str | None = None) -> ddb.TableV2:
            return ddb.TableV2(
                self,
                name,
                table_name=f"warmlink-{env_name}-{name}",
                partition_key=key(pk),
                sort_key=key(sk) if sk else None,
                global_secondary_indexes=list(gsis),
                time_to_live_attribute=ttl,
                removal_policy=removal,
            )

        self.tables = {
            t.name: table(t.name, t.pk, t.sk, gsis=[gsi(i.name, i.pk, i.sk) for i in t.indexes], ttl=t.ttl) for t in TABLES
        }

        for k, value in DEFAULTS.items():
            ssm.StringParameter(
                self,
                f"Param-{k.replace('/', '-')}",
                parameter_name=param_path(env_name, k),
                string_value=value if isinstance(value, str) else json.dumps(value),
            )

        self._accounts(env_name, removal)
        self._inventory(env_name, removal)

    def _function(self, name: str, handler: str, env_name: str, removal: RemovalPolicy, environment: dict | None = None) -> lambda_.Function:
        log_group = logs.LogGroup(self, f"{name}Logs", retention=logs.RetentionDays.ONE_MONTH, removal_policy=removal)
        return lambda_.Function(
            self,
            name,
            function_name=f"warmlink-{env_name}-{name}",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            code=self._code,
            handler=handler,
            memory_size=256,
            timeout=Duration.seconds(10),
            log_group=log_group,
            environment={"TABLE_PREFIX": f"warmlink-{env_name}-", **(environment or {})},
        )

    def _accounts(self, env_name: str, removal: RemovalPolicy) -> None:
        """HLD L1 to L4: Cognito, its triggers, login and profile/admin Lambdas, and the HTTP API."""
        self._code = lambda_.Code.from_asset(lambda_asset())
        users = self.tables["Users"]

        pool = cognito.UserPool(
            self,
            "UserPool",
            user_pool_name=f"warmlink-{env_name}",
            self_sign_up_enabled=True,  # volunteers only; L1/L2 enforce the role (FR-2.2, FR-2.3)
            sign_in_aliases=cognito.SignInAliases(email=True),
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(required=True, mutable=True),
                fullname=cognito.StandardAttribute(required=True, mutable=True),
                phone_number=cognito.StandardAttribute(required=True, mutable=True),
            ),
            custom_attributes={"role": cognito.StringAttribute(mutable=True)},
            password_policy=cognito.PasswordPolicy(
                min_length=8, require_lowercase=True, require_uppercase=True, require_digits=True, require_symbols=False
            ),
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            user_invitation=cognito.UserInvitationConfig(
                email_subject="Your Warm Link account",
                email_body="An admin created a Warm Link account for you. Log in with {username} and the temporary password "
                "{####}, then set your own password.",
            ),
            removal_policy=removal,
        )
        client = pool.add_client(
            "App",
            auth_flows=cognito.AuthFlow(admin_user_password=True),  # login goes through L3, never the client
            generate_secret=False,
            prevent_user_existence_errors=True,
            read_attributes=cognito.ClientAttributes()
            .with_standard_attributes(email=True, email_verified=True, fullname=True, phone_number=True)
            .with_custom_attributes("role"),
            # custom:role is left out, so the app can never set its own role.
            write_attributes=cognito.ClientAttributes().with_standard_attributes(email=True, fullname=True, phone_number=True),
        )

        # The pool ARN can't be referenced from its own triggers (circular dependency), so they get a region-wide ARN.
        any_pool = f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/*"
        pre_signup = self._function("PreSignup", "warmlink.accounts.triggers.pre_signup", env_name, removal)
        users.grant_read_data(pre_signup)
        post_confirmation = self._function("PostConfirmation", "warmlink.accounts.triggers.post_confirmation", env_name, removal)
        users.grant_read_write_data(post_confirmation)
        post_confirmation.add_to_role_policy(
            iam.PolicyStatement(actions=["cognito-idp:AdminUpdateUserAttributes", "cognito-idp:AdminDeleteUser"], resources=[any_pool])
        )
        pool.add_trigger(cognito.UserPoolOperation.PRE_SIGN_UP, pre_signup)
        pool.add_trigger(cognito.UserPoolOperation.POST_CONFIRMATION, post_confirmation)

        cognito_env = {"USER_POOL_ID": pool.user_pool_id, "CLIENT_ID": client.user_pool_client_id}
        login = self._function("Login", "warmlink.accounts.login.handler", env_name, removal, cognito_env)
        users.grant_read_data(login)
        pool.grant(login, "cognito-idp:AdminInitiateAuth", "cognito-idp:AdminRespondToAuthChallenge", "cognito-idp:AdminGetUser")

        accounts = self._function("Accounts", "warmlink.accounts.profile.handler", env_name, removal, cognito_env)
        users.grant_read_write_data(accounts)
        pool.grant(
            accounts,
            "cognito-idp:AdminCreateUser",
            "cognito-idp:AdminDeleteUser",
            "cognito-idp:AdminDisableUser",
            "cognito-idp:AdminUserGlobalSignOut",
        )

        api = apigw.HttpApi(
            self,
            "Api",
            api_name=f"warmlink-{env_name}",
            cors_preflight=apigw.CorsPreflightOptions(
                allow_origins=APP_ORIGINS,
                allow_methods=[apigw.CorsHttpMethod.ANY],
                allow_headers=["authorization", "content-type"],
                max_age=Duration.hours(1),
            ),
        )
        # Throttle every route, mainly to slow password guessing on /login.
        stage = api.default_stage.node.default_child
        stage.add_property_override("DefaultRouteSettings", {"ThrottlingRateLimit": 20, "ThrottlingBurstLimit": 40})

        jwt = authorizers.HttpUserPoolAuthorizer("Cognito", pool, user_pool_clients=[client])
        self._api, self._jwt = api, jwt
        login_routes = integrations.HttpLambdaIntegration("LoginIntegration", login)
        accounts_routes = integrations.HttpLambdaIntegration("AccountsIntegration", accounts)
        for path in ("/login", "/login/new-password"):
            api.add_routes(path=path, methods=[apigw.HttpMethod.POST], integration=login_routes)
        for path, methods in {
            "/me": [apigw.HttpMethod.GET, apigw.HttpMethod.PATCH],
            "/admin/users": [apigw.HttpMethod.GET, apigw.HttpMethod.POST],
            "/admin/users/{id}/deactivate": [apigw.HttpMethod.POST],
        }.items():
            api.add_routes(path=path, methods=methods, integration=accounts_routes, authorizer=jwt)

        CfnOutput(self, "ApiUrl", value=api.api_endpoint)
        CfnOutput(self, "UserPoolId", value=pool.user_pool_id)
        CfnOutput(self, "UserPoolClientId", value=client.user_pool_client_id)

    def _routes(self, name: str, fn: lambda_.Function, routes: dict[str, list[apigw.HttpMethod]]) -> None:
        integration = integrations.HttpLambdaIntegration(f"{name}Integration", fn)
        for path, methods in routes.items():
            self._api.add_routes(path=path, methods=methods, integration=integration, authorizer=self._jwt)

    def _inventory(self, env_name: str, removal: RemovalPolicy) -> None:
        """HLD L6 (warehouse bundles) and L7 (shelter requests)."""
        t = self.tables
        warehouse = self._function("Warehouse", "warmlink.warehouse.handler.handler", env_name, removal)
        t["Users"].grant_read_data(warehouse)
        t["Bundles"].grant_read_write_data(warehouse)
        t["Config"].grant_read_write_data(warehouse)  # bundle#<id> uniqueness claims
        self._routes(
            "Warehouse",
            warehouse,
            {
                "/bundles": [apigw.HttpMethod.GET, apigw.HttpMethod.POST],
                "/bundles/{id}": [apigw.HttpMethod.PATCH, apigw.HttpMethod.DELETE],
            },
        )

        shelter = self._function("Shelter", "warmlink.shelter.handler.handler", env_name, removal)
        t["Users"].grant_read_data(shelter)
        t["Requests"].grant_read_write_data(shelter)
        self._routes(
            "Shelter",
            shelter,
            {
                "/requests": [apigw.HttpMethod.GET, apigw.HttpMethod.POST],
                "/requests/{id}": [apigw.HttpMethod.PATCH],
                "/requests/{id}/cancel": [apigw.HttpMethod.POST],
            },
        )
