"""Warm Link stack. Tables follow plan §3; SSM defaults come from warmlink.shared.config (plan §2.5)."""

import json

from aws_cdk import ArnFormat, CfnOutput, Duration, RemovalPolicy, Stack, TimeZone
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as sources
from aws_cdk import aws_location as location
from aws_cdk import aws_logs as logs
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_scheduler_targets as targets
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from warmlink.shared.config import DEFAULTS, param_path
from warmlink.shared.tables import TABLES
from warmlink_infra.bundle import lambda_asset

# Origins the app is served from: Vite dev server, and the Capacitor Android WebView (iOS would need capacitor://,
# which API Gateway rejects; add an https scheme there if iOS ever ships).
APP_ORIGINS = ["http://localhost:5173", "https://localhost"]
# shortcut: the SNS platform application holds the Firebase key, so it was made by hand, not in this stack.
PUSH_APP = "warmlink-android"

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
        self._allocation(env_name, removal)
        self._matching(env_name, removal)
        self._delivery(env_name, removal)
        self._admin(env_name, removal)

    def _function(
        self, name: str, handler: str, env_name: str, removal: RemovalPolicy, environment: dict | None = None,
        timeout: Duration = Duration.seconds(10), memory: int = 256,
    ) -> lambda_.Function:
        log_group = logs.LogGroup(self, f"{name}Logs", retention=logs.RetentionDays.ONE_MONTH, removal_policy=removal)
        return lambda_.Function(
            self,
            name,
            function_name=f"warmlink-{env_name}-{name}",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            code=self._code,
            handler=handler,
            memory_size=memory,
            timeout=timeout,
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
            # A user changing their own email keeps the old one until the new one is verified (no email takeover).
            keep_original=cognito.KeepOriginalAttrs(email=True),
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

        accounts = self._accounts_fn = self._function("Accounts", "warmlink.accounts.profile.handler", env_name, removal, cognito_env)
        users.grant_read_write_data(accounts)
        pool.grant(
            accounts,
            "cognito-idp:AdminCreateUser",
            "cognito-idp:AdminDeleteUser",
            "cognito-idp:AdminDisableUser",
            "cognito-idp:AdminUserGlobalSignOut",
        )
        push_app = self.format_arn(service="sns", resource="app", resource_name=f"GCM/{PUSH_APP}")
        accounts.add_environment("PUSH_APP_ARN", push_app)
        accounts.add_to_role_policy(iam.PolicyStatement(actions=["sns:CreatePlatformEndpoint"], resources=[push_app]))
        accounts.add_to_role_policy(iam.PolicyStatement(actions=["sns:SetEndpointAttributes"], resources=[
            self.format_arn(service="sns", resource="endpoint", resource_name=f"GCM/{PUSH_APP}/*")]))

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
            "/me/availability": [apigw.HttpMethod.PATCH],
            "/me/device": [apigw.HttpMethod.POST],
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

    def _admin(self, env_name: str, removal: RemovalPolicy) -> None:
        """HLD L8: the Admin views (FR-6.2, FR-6.3, FR-6.5), cancelling a delivery and marking goods lost (FR-6.5)."""
        admin = self._function("Admin", "warmlink.admin.handler.handler", env_name, removal,
                               timeout=Duration.seconds(29))  # simulate waits for the allocation start; under the API limit
        self.tables["Users"].grant_read_data(admin)
        self.tables["AgentRuns"].grant_read_data(admin)
        self.tables["Config"].grant_read_write_data(admin)  # weather status, simulated cold snaps
        admin.add_environment("ALLOCATION_START_FUNCTION", self._allocation_start.function_name)
        self._allocation_start.grant_invoke(admin)
        for name in ("Orders", "Requests", "Bundles", "TripCounters", "Notifications", "AuditLog"):
            self.tables[name].grant_read_write_data(admin)
        self._can_push(admin)  # the cancel notice
        get, post = [apigw.HttpMethod.GET], [apigw.HttpMethod.POST]
        self._routes("Admin", admin, {"/admin/orders": get, "/admin/requests": get, "/admin/runs": get,
                                      "/admin/runs/{runId}": get, "/admin/flags": get,
                                      "/admin/orders/{id}/cancel": post, "/admin/orders/{id}/mark-lost": post,
                                      "/admin/cold-snap": post, "/admin/flags/handled": post})

    def _queue(self, name: str, env_name: str, visibility: Duration, fifo: bool = False) -> sqs.Queue:
        """Every queue gets a dead-letter queue after 3 failed attempts (plan §2.2). A FIFO queue needs a FIFO DLQ."""
        suffix = ".fifo" if fifo else ""
        dlq = sqs.Queue(
            self, f"{name}Dlq", queue_name=f"warmlink-{env_name}-{name}-dlq{suffix}", retention_period=Duration.days(14),
            fifo=fifo or None,
        )
        return sqs.Queue(
            self, name, queue_name=f"warmlink-{env_name}-{name}{suffix}", visibility_timeout=visibility, fifo=fifo or None,
            dead_letter_queue=sqs.DeadLetterQueue(queue=dlq, max_receive_count=3),
        )

    def _allocation(self, env_name: str, removal: RemovalPolicy) -> None:
        """HLD L12 (island builder + fan-out) and L13 (one Agent-1 instance per message), plan §2.1a/§2.1b."""
        t = self.tables
        instance_timeout = Duration.minutes(5)
        allocation = self._queue("allocation", env_name, visibility=Duration.minutes(30))  # well over the Lambda timeout
        round1 = self._round1 = self._queue("round1", env_name, visibility=Duration.minutes(30))  # over Agent-2's timeout

        start = self._function(
            "AllocationStart", "warmlink.allocation.run.start_handler", env_name, removal,
            {"ALLOCATION_QUEUE_URL": allocation.queue_url}, timeout=Duration.minutes(2), memory=512,
        )
        for name in ("Users", "Bundles", "Requests"):
            t[name].grant_read_data(start)
        t["AgentRuns"].grant_read_write_data(start)
        t["Config"].grant_read_write_data(start)  # run lock
        allocation.grant_send_messages(start)

        instance = self._function(
            "Agent1", "warmlink.allocation.run.instance_handler", env_name, removal,
            {"ROUND1_QUEUE_URL": round1.queue_url}, timeout=instance_timeout, memory=512,
        )
        t["Users"].grant_read_data(instance)
        for name in ("Bundles", "Requests", "Orders", "AgentRuns", "Config"):
            t[name].grant_read_write_data(instance)
        round1.grant_send_messages(instance)
        instance.add_event_source(sources.SqsEventSource(allocation, batch_size=1, report_batch_item_failures=True))

        for hour in (5, 17):  # FR-7.0: 05:00 and 17:00 IST
            scheduler.Schedule(
                self, f"Agent1At{hour:02d}",
                schedule_name=f"warmlink-{env_name}-agent1-{hour:02d}",
                schedule=scheduler.ScheduleExpression.cron(minute="0", hour=str(hour), time_zone=TimeZone.ASIA_KOLKATA),
                target=targets.LambdaInvoke(start, input=scheduler.ScheduleTargetInput.from_object({"trigger": "scheduled"}), retry_attempts=2),
            )

        # Admin "run now" (FR-6.4): the API answers at once and the run continues asynchronously.
        self._accounts_fn.add_environment("ALLOCATION_START_FUNCTION", start.function_name)
        start.grant_invoke(self._accounts_fn)
        self._allocation_start = start

        # L16 cold-snap watcher (FR-7.6): Open-Meteo every 3 h, district snap state in Config, district-only extra runs.
        watcher = self._function("ColdSnap", "warmlink.allocation.coldsnap.handler", env_name, removal,
                                 {"ALLOCATION_START_FUNCTION": start.function_name}, timeout=Duration.minutes(2))  # one forecast per district
        t["Users"].grant_read_data(watcher)
        t["Config"].grant_read_write_data(watcher)
        start.grant_invoke(watcher)
        scheduler.Schedule(
            self, "ColdSnapCheck",
            schedule_name=f"warmlink-{env_name}-cold-snap",
            schedule=scheduler.ScheduleExpression.cron(minute="0", hour="0/3", time_zone=TimeZone.ASIA_KOLKATA),
            target=targets.LambdaInvoke(watcher, retry_attempts=1),
        )
        self._routes("AdminAgents", self._accounts_fn, {"/admin/agents/{agent}/run": [apigw.HttpMethod.POST]})

    def _matching(self, env_name: str, removal: RemovalPolicy) -> None:
        """HLD L14 (Agent-2, Round 1), L5 (volunteer ping endpoints) and L21 (accept processor), plan §2.4."""
        t, round1 = self.tables, self._round1
        accepts = self._queue("accepts", env_name, visibility=Duration.minutes(2), fifo=True)

        agent2 = self._function(
            "Agent2", "warmlink.matching.agent2.handler", env_name, removal,
            {"ROUND1_QUEUE_URL": round1.queue_url}, timeout=Duration.minutes(5),
        )
        for name in ("Users", "TripCounters", "AgentRuns"):
            t[name].grant_read_data(agent2)
        for name in ("Orders", "Pings", "Notifications"):
            t[name].grant_read_write_data(agent2)
        round1.grant_send_messages(agent2)  # quiet hours: the message is put back with a delay
        agent2.add_event_source(sources.SqsEventSource(round1, batch_size=1, report_batch_item_failures=True))

        pings = self._function("PingsApi", "warmlink.matching.pings_api.handler", env_name, removal, {"ACCEPTS_QUEUE_URL": accepts.queue_url})
        for name in ("Users", "Orders"):
            t[name].grant_read_data(pings)
        t["Pings"].grant_read_write_data(pings)
        accepts.grant_send_messages(pings)
        self._routes(
            "PingsApi",
            pings,
            {
                "/pings": [apigw.HttpMethod.GET],
                "/pings/{orderId}/accept": [apigw.HttpMethod.POST],
                "/pings/{orderId}/status": [apigw.HttpMethod.GET],
                "/pings/{orderId}/dismiss": [apigw.HttpMethod.POST],
            },
        )

        processor = self._function("AcceptProcessor", "warmlink.matching.accept.handler", env_name, removal, timeout=Duration.seconds(30))
        t["Users"].grant_read_data(processor)
        for name in ("Orders", "Pings", "TripCounters", "Notifications"):  # Notifications: FR-4.8
            t[name].grant_read_write_data(processor)
        # One message per call: with FIFO, a failure must stop that order's later accepts, which batch size 1 gives.
        processor.add_event_source(sources.SqsEventSource(accepts, batch_size=1, report_batch_item_failures=True))

        # Agent-3 (HLD L15): one-off round timers call it when a ping window closes; a 30-min sweep catches lost ones.
        name = f"warmlink-{env_name}-Agent3"
        arn = self.format_arn(service="lambda", resource="function", resource_name=name, arn_format=ArnFormat.COLON_RESOURCE_NAME)
        timer_role = iam.Role(self, "RoundTimerRole", assumed_by=iam.ServicePrincipal(
                                  "scheduler.amazonaws.com", conditions={"StringEquals": {"aws:SourceAccount": self.account}}),
                              description="EventBridge Scheduler round timers invoke Agent-3")
        prefix = f"warmlink-{env_name}-r-"
        self._timer_env = {"TIMER_PREFIX": prefix, "AGENT3_ARN": arn, "SCHEDULER_ROLE_ARN": timer_role.role_arn}
        self._timer_policy = [
            iam.PolicyStatement(actions=["scheduler:CreateSchedule"], resources=[
                self.format_arn(service="scheduler", resource="schedule", resource_name=f"default/{prefix}*")]),
            iam.PolicyStatement(actions=["iam:PassRole"], resources=[timer_role.role_arn]),
        ]
        agent3 = self._function("Agent3", "warmlink.matching.agent3.handler", env_name, removal, self._timer_env,
                                timeout=Duration.minutes(5))
        timer_role.add_to_policy(iam.PolicyStatement(actions=["lambda:InvokeFunction"], resources=[agent3.function_arn]))
        for name_ in ("Users", "TripCounters"):
            t[name_].grant_read_data(agent3)
        for name_ in ("Orders", "Pings", "Notifications", "Bundles", "Requests"):
            t[name_].grant_read_write_data(agent3)
        for fn in (agent2, agent3):
            self._can_set_timers(fn)
        for fn in (agent2, agent3, processor):
            self._can_push(fn)
        scheduler.Schedule(
            self, "StuckRoundSweep", schedule_name=f"warmlink-{env_name}-stuck-round-sweep",
            description="Agent-3 closes rounds whose timer never fired",
            schedule=scheduler.ScheduleExpression.rate(Duration.minutes(30)),
            target=targets.LambdaInvoke(agent3, input=scheduler.ScheduleTargetInput.from_object({"sweep": True}), retry_attempts=2),
        )

    def _can_push(self, fn: lambda_.Function) -> None:
        """Notices also go to the phone app (shared/push.py): publish to its SNS endpoints, forget dead ones."""
        fn.add_to_role_policy(iam.PolicyStatement(actions=["sns:Publish", "sns:GetEndpointAttributes"], resources=[
            self.format_arn(service="sns", resource="endpoint", resource_name=f"GCM/{PUSH_APP}/*")]))
        self.tables["Users"].grant(fn, "dynamodb:GetItem", "dynamodb:UpdateItem")

    def _can_set_timers(self, fn: lambda_.Function) -> None:
        for k, v in self._timer_env.items():
            fn.add_environment(k, v)
        for statement in self._timer_policy:
            fn.add_to_role_policy(statement)

    def _delivery(self, env_name: str, removal: RemovalPolicy) -> None:
        """HLD L5 delivery steps, L6/L7 delivery views and L9 location, in one Lambda; the tracker for DF-2."""
        t = self.tables
        tracker = location.CfnTracker(
            self, "VolunteerTracker", tracker_name=f"warmlink-{env_name}-volunteer-positions",  # renamed: a filter change replaces it
            description="Volunteer positions during an active trip only (FR-9.2)",
            position_filtering="AccuracyBased",  # TimeBased keeps one fix per 30 s and could drop the arrival
        )
        fn = self._function("Delivery", "warmlink.delivery.handler.handler", env_name, removal, {"TRACKER_NAME": tracker.tracker_name})
        t["Users"].grant_read_data(fn)
        for name in ("Orders", "Bundles", "TripCounters", "Notifications", "AuditLog", "Requests"):  # Requests: Goods returned reopens lines
            t[name].grant_read_write_data(fn)
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["geo:BatchUpdateDevicePosition", "geo:GetDevicePosition"], resources=[tracker.attr_arn],
        ))
        self._can_set_timers(fn)  # a volunteer cancel re-enters the round (FR-8.7)

        # Pickup deadline sweeper (HLD L17, FR-3.8): every :00 and :30 (so 04:30 and 16:30), plus 04:50 and 16:50,
        # which finish before the 05:00 and 17:00 runs take the lock, so most no-shows' pieces are in those runs. An
        # order at the warehouse at its deadline gets 30 min more and, if it expires, waits for the following run.
        sweeper = self._function("DeadlineSweeper", "warmlink.delivery.sweeper.handler", env_name, removal, timeout=Duration.minutes(5))
        for name in ("Orders", "Bundles", "Requests", "Notifications", "AuditLog"):
            t[name].grant_read_write_data(sweeper)
        for f in (fn, sweeper):
            self._can_push(f)
        for sid, minute, hour in (("Half", "0,30", "*"), ("BeforeRuns", "50", "4,16")):
            scheduler.Schedule(
                self, f"DeadlineSweep{sid}", schedule_name=f"warmlink-{env_name}-deadline-sweep-{sid.lower()}",
                description="Expire confirmed orders not picked up by their deadline",
                schedule=scheduler.ScheduleExpression.cron(minute=minute, hour=hour, time_zone=TimeZone.ASIA_KOLKATA),
                target=targets.LambdaInvoke(sweeper, retry_attempts=2),
            )
        get, post = apigw.HttpMethod.GET, apigw.HttpMethod.POST
        steps = ("reached-warehouse", "goods-received", "reached-shelter", "goods-delivered", "otp", "cancel",
                 "volunteer-reached", "goods-given", "goods-returned", "problem", "otp/regenerate")
        routes = {
            "/me/orders": [get], "/me/history": [get], "/trips": [post], "/location": [post],
            "/warehouse/orders": [get], "/shelter/deliveries": [get],
            "/orders/{orderId}": [get], "/orders/{orderId}/location": [get],
            **{f"/orders/{{orderId}}/{step}": [post] for step in steps},
        }
        routes["/orders/{orderId}/otp"] = [get, post]
        self._routes("Delivery", fn, routes)
