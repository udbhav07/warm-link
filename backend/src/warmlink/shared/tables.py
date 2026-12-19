"""DynamoDB tables (plan §3): keys, indexes and TTL attributes. The CDK stack and the moto-backed tests both build from
this list, so a key change here reaches both. All keys are strings.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Index:
    name: str
    pk: str
    sk: str | None = None


@dataclass(frozen=True)
class Table:
    name: str
    pk: str
    sk: str | None = None
    indexes: tuple[Index, ...] = field(default_factory=tuple)
    ttl: str | None = None


TABLES: tuple[Table, ...] = (
    # Users also holds the phone#/email# uniqueness rows (userId = "phone#+91...").
    Table("Users", "userId", indexes=(Index("byPhone", "phone"), Index("byEmail", "email"), Index("byRoleDistrict", "role", "district"))),
    Table("Bundles", "warehouseId", "bundleId", indexes=(Index("byBundleId", "bundleId"),)),
    Table("Requests", "shelterId", "requestId"),
    Table(
        "Orders",
        "orderId",
        indexes=(
            Index("byWarehouseStatus", "warehouseId", "status"),
            Index("byShelterStatus", "shelterId", "status"),
            Index("byVolunteerStatus", "volunteerId", "status"),
            Index("byStatusDeadline", "status", "deadline"),
        ),
    ),
    Table("Pings", "orderId", "volunteerId", indexes=(Index("byVolunteer", "volunteerId", "sentAt"),), ttl="expiresAtEpoch"),
    # The run row has instance = "run", so byStarted lists runs newest first for the admin view.
    Table("AgentRuns", "runId", "instance", indexes=(Index("byStarted", "instance", "startedAt"),)),
    Table("Notifications", "userId", "ts", ttl="expiresAtEpoch"),
    Table("TripCounters", "volunteerId", "date", ttl="expiresAtEpoch"),
    Table("AuditLog", "entityId", "ts"),
    # Also holds global uniqueness claims that no other table can enforce, e.g. bundle#<bundleId> (FR-4.3).
    Table("Config", "pk"),
)
