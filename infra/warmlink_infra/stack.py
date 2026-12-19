"""Warm Link stack. Tables follow plan §3; SSM defaults come from warmlink.shared.config (plan §2.5)."""

import json

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from warmlink.shared.config import DEFAULTS, param_path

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
            # Users also holds the phone#/email# uniqueness rows (userId = "phone#+91...").
            "Users": table("Users", "userId", gsis=[gsi("byPhone", "phone"), gsi("byEmail", "email"), gsi("byRoleDistrict", "role", "district")]),
            "Bundles": table("Bundles", "warehouseId", "bundleId", gsis=[gsi("byBundleId", "bundleId")]),
            "Requests": table("Requests", "shelterId", "requestId"),
            "Orders": table(
                "Orders",
                "orderId",
                gsis=[
                    gsi("byWarehouseStatus", "warehouseId", "status"),
                    gsi("byShelterStatus", "shelterId", "status"),
                    gsi("byVolunteerStatus", "volunteerId", "status"),
                    gsi("byStatusDeadline", "status", "deadline"),
                ],
            ),
            "Pings": table("Pings", "orderId", "volunteerId", gsis=[gsi("byVolunteer", "volunteerId", "sentAt")], ttl="expiresAtEpoch"),
            # The run row has instance = "run", so byStarted lists runs newest first for the admin view.
            "AgentRuns": table("AgentRuns", "runId", "instance", gsis=[gsi("byStarted", "instance", "startedAt")]),
            "Notifications": table("Notifications", "userId", "ts", ttl="expiresAtEpoch"),
            "TripCounters": table("TripCounters", "volunteerId", "date", ttl="expiresAtEpoch"),
            "AuditLog": table("AuditLog", "entityId", "ts"),
            "Config": table("Config", "pk"),
        }

        for k, value in DEFAULTS.items():
            ssm.StringParameter(
                self,
                f"Param-{k.replace('/', '-')}",
                parameter_name=param_path(env_name, k),
                string_value=value if isinstance(value, str) else json.dumps(value),
            )
