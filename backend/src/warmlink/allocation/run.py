"""Agent-1 runs: island builder and fan-out (L12), one instance per message (L13), run lock (plan §2.1a, §2.1b).

    start ─ lock ─ read tables ─ islands ─ batches ─ run row + instance rows ─ one SQS message per instance
    instance ─ plan (or resume the saved one) ─ save each order ─ mark itself done + count down, in one transaction
    last instance ─ finish the run row ─ release the lock ─ {runId} on round1 (Agent-2)
"""

import json
import logging
import os
from datetime import UTC, datetime, timedelta

import boto3
from botocore.exceptions import ClientError

from warmlink.allocation import data
from warmlink.allocation.commit import Outcome, save
from warmlink.allocation.inputs import Instance, build_instance
from warmlink.allocation.islands import batch, build_islands
from warmlink.allocation.plan import RunFailed, plan_instance
from warmlink.shared import db
from warmlink.shared.config import DEFAULTS
from warmlink.shared.enums import Role, RunStatus, RunTrigger
from warmlink.shared.ids import new_run_id
from warmlink.shared.models import AgentRun, Order

log = logging.getLogger()
log.setLevel(logging.INFO)

LOCK_KEY = "agent1#lock"
LOCK_TTL = timedelta(minutes=60)  # well over the 15-minute Lambda limit plus 3 queue retries
RUN = "run"
DONE = (RunStatus.COMMITTED, RunStatus.PARTIAL, RunStatus.AI_FALLBACK, RunStatus.FAILED)


def _now() -> datetime:
    return datetime.now(UTC)


def _sqs():
    return boto3.client("sqs")


def _put_run(row: AgentRun) -> None:
    db.table("AgentRuns").put_item(Item=db.to_ddb(row.to_item()))


def _get_run(run_id: str, instance: str) -> AgentRun | None:
    item = db.table("AgentRuns").get_item(Key={"runId": run_id, "instance": instance}, ConsistentRead=True).get("Item")
    return AgentRun.model_validate(db.from_ddb(item)) if item else None


# ---------------------------------------------------------------- lock


def take_lock(run_id: str, now: datetime) -> str | None:
    """None when taken; otherwise the runId that holds it. An expired lock (a crashed run) can be taken over."""
    try:
        db.table("Config").put_item(
            Item={"pk": LOCK_KEY, "runId": run_id, "expiresAt": (now + LOCK_TTL).isoformat()},
            ConditionExpression="attribute_not_exists(pk) OR expiresAt < :now",
            ExpressionAttributeValues={":now": now.isoformat()},
        )
        return None
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        held = db.table("Config").get_item(Key={"pk": LOCK_KEY}, ConsistentRead=True).get("Item") or {}
        return held.get("runId", "?")


def release_lock(run_id: str) -> None:
    try:
        db.table("Config").delete_item(Key={"pk": LOCK_KEY}, ConditionExpression="runId = :r", ExpressionAttributeValues={":r": run_id})
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise  # someone else's lock (ours expired and was taken over): leave it


# ---------------------------------------------------------------- start (L12)


def _read_instance(now: datetime, shelters: set[str] | None = None, warehouses: set[str] | None = None) -> Instance:
    wh = data.places(Role.WAREHOUSE, warehouses)
    sh = data.places(Role.SHELTER, shelters)
    return build_instance(wh, sh, data.volunteers(), data.bundles({w.user_id for w in wh}), data.requests({s.user_id for s in sh}), now)


def start(trigger: RunTrigger, now: datetime | None = None) -> dict:
    now = now or _now()
    run_id = new_run_id(now)
    held = take_lock(run_id, now)
    if held:
        # shortcut: the plan retries a locked run 10 min later via a one-off EventBridge schedule; for now the
        # caller (scheduler or admin) gets "locked" and the next scheduled run picks the work up.
        log.info(json.dumps({"event": "run_locked", "runId": run_id, "heldBy": held, "trigger": trigger}))
        return {"runId": None, "status": "locked", "heldBy": held}
    try:
        inst = _read_instance(now)
        max_shelters = int(DEFAULTS["allocation/island_max_shelters"])
        plan = build_islands(inst, max_shelters)
        bins = batch(plan.islands, max_shelters)
        _put_run(
            AgentRun(
                run_id=run_id, instance=RUN, trigger=trigger, started_at=now, instances=len(bins), running=len(bins),
                left_out=plan.left_out, cut_pairs=plan.cut_pairs,
                status=RunStatus.RUNNING if bins else RunStatus.COMMITTED, finished_at=None if bins else now,
            )
        )
        for n, islands in enumerate(bins, start=1):
            _put_run(
                AgentRun(
                    run_id=run_id, instance=f"instance#{n}", trigger=trigger, started_at=now,
                    shelter_ids=sorted({s for i in islands for s in i.shelters}),
                    warehouse_ids=sorted({w for i in islands for w in i.warehouses}),
                )
            )
        if not bins:
            release_lock(run_id)
        for n in range(1, len(bins) + 1):
            _sqs().send_message(QueueUrl=os.environ["ALLOCATION_QUEUE_URL"], MessageBody=json.dumps({"runId": run_id, "instance": f"instance#{n}"}))
    except Exception:
        release_lock(run_id)
        raise
    log.info(json.dumps({"event": "run_started", "runId": run_id, "instances": len(bins), "leftOut": plan.left_out, "cutPairs": plan.cut_pairs}))
    return {"runId": run_id, "status": "started", "instances": len(bins)}


# ---------------------------------------------------------------- one instance (L13)


def run_instance(run_id: str, instance: str) -> RunStatus | None:
    row = _get_run(run_id, instance)
    if row is None or row.status in DONE:
        return None  # a redelivered message for finished work
    if row.status == RunStatus.COMMITTING:
        orders = [Order.model_validate(o) for o in row.plan]  # resume the saved plan; never re-plan
    else:
        try:
            inst = _read_instance(row.started_at, set(row.shelter_ids), set(row.warehouse_ids))
            orders = plan_instance(inst, run_id, row.started_at, id_prefix=f"{run_id}#{instance.split('#')[1]}").orders
        except RunFailed as e:
            log.error(json.dumps({"event": "instance_failed", "runId": run_id, "instance": instance, "error": str(e)}))
            return _finish(row, RunStatus.FAILED, [], error=str(e)[:1000])
        db.table("AgentRuns").update_item(
            Key={"runId": run_id, "instance": instance},
            UpdateExpression="SET #s = :c, #p = :p, plannedOrderIds = :ids",
            ConditionExpression="#s = :r",
            ExpressionAttributeNames={"#s": "status", "#p": "plan"},
            ExpressionAttributeValues={
                ":c": RunStatus.COMMITTING.value, ":r": RunStatus.RUNNING.value,
                ":p": [db.to_ddb(o.to_item()) for o in orders], ":ids": [o.order_id for o in orders],
            },
        )
    skipped = [o.order_id for o in orders if save(o) == Outcome.SKIPPED]
    return _finish(row, RunStatus.PARTIAL if skipped else RunStatus.COMMITTED, skipped)


def _finish(row: AgentRun, status: RunStatus, skipped: list[str], error: str | None = None) -> RunStatus | None:
    """Mark this instance done and count the run down in one transaction, so a retry can't count twice."""
    t = db.table("AgentRuns")
    values = {":done": status.value, ":running": RunStatus.RUNNING.value, ":committing": RunStatus.COMMITTING.value,
              ":skipped": skipped, ":at": _now().isoformat()}
    sets = "SET #s = :done, skippedOrderIds = :skipped, finishedAt = :at"
    if error:
        sets += ", #e = :err"
        values[":err"] = error
    try:
        t.meta.client.transact_write_items(
            TransactItems=[
                {"Update": {"TableName": t.name, "Key": {"runId": row.run_id, "instance": row.instance}, "UpdateExpression": sets,
                            "ConditionExpression": "#s IN (:running, :committing)",
                            "ExpressionAttributeNames": {"#s": "status", **({"#e": "error"} if error else {})},
                            "ExpressionAttributeValues": values}},
                {"Update": {"TableName": t.name, "Key": {"runId": row.run_id, "instance": RUN},
                            "UpdateExpression": "SET running = running - :one", "ConditionExpression": "running > :zero",
                            "ExpressionAttributeValues": {":one": 1, ":zero": 0}}},
            ]
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        return None  # another delivery already finished this instance
    run = _get_run(row.run_id, RUN)
    if run and run.running == 0:
        _finish_run(row.run_id)
    return status


def _finish_run(run_id: str) -> None:
    items = db.table("AgentRuns").query(KeyConditionExpression="runId = :r", ExpressionAttributeValues={":r": run_id}, ConsistentRead=True)["Items"]
    statuses = {i["status"] for i in items if i["instance"] != RUN}
    final = RunStatus.FAILED if statuses == {RunStatus.FAILED.value} else (
        RunStatus.COMMITTED if statuses <= {RunStatus.COMMITTED.value} else RunStatus.PARTIAL)
    try:
        db.table("AgentRuns").update_item(
            Key={"runId": run_id, "instance": RUN},
            UpdateExpression="SET #s = :f, finishedAt = :at",
            ConditionExpression="#s = :running",  # only one finisher hands over to Agent-2
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":f": final.value, ":running": RunStatus.RUNNING.value, ":at": _now().isoformat()},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return
    release_lock(run_id)
    if os.environ.get("ROUND1_QUEUE_URL"):  # Agent-2 arrives in build step 4
        _sqs().send_message(QueueUrl=os.environ["ROUND1_QUEUE_URL"], MessageBody=json.dumps({"runId": run_id}))
    log.info(json.dumps({"event": "run_finished", "runId": run_id, "status": final}))


# ---------------------------------------------------------------- Lambda entry points


def start_handler(event, _context):
    """EventBridge Scheduler (05:00 / 17:00 IST) or the admin "run now" button, invoked asynchronously."""
    return start(RunTrigger(event.get("trigger", RunTrigger.SCHEDULED)))


def instance_handler(event, _context):
    """allocation queue; failures are reported per message so one bad instance doesn't redeliver the rest."""
    failures = []
    for record in event.get("Records", []):
        body = json.loads(record["body"])
        try:
            run_instance(body["runId"], body["instance"])
        except Exception:
            log.exception(json.dumps({"event": "instance_error", **body}))
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
