"""Agent-1 runs: island builder and fan-out (L12), one instance per message (L13), run lock (plan §2.1a, §2.1b).

    start ─ lock ─ read tables ─ islands ─ batches ─ run row + instance rows ─ one SQS message per instance
    instance ─ plan (or resume the saved one) ─ save each order ─ mark itself done + count down, in one transaction
    last instance ─ finish the run row ─ release the lock ─ {runId} on round1 (Agent-2)
"""

import json
import logging
import os
import time
from datetime import UTC, datetime, timedelta

import boto3
from botocore.exceptions import ClientError

from warmlink.allocation import coldsnap, data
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
LOCK_TTL = timedelta(minutes=120)  # over 3 receives x 30-min visibility + the 5-min Lambda timeout
RUN = "run"
MAX_RECEIVES = 3  # the allocation queue's dead-letter max_receive_count (infra _queue)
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
        old = db.table("Config").put_item(
            Item={"pk": LOCK_KEY, "runId": run_id, "expiresAt": (now + LOCK_TTL).isoformat()},
            ConditionExpression="attribute_not_exists(pk) OR expiresAt < :now",
            ExpressionAttributeValues={":now": now.isoformat()},
            ReturnValues="ALL_OLD",
        ).get("Attributes")
        if old:
            reap(old["runId"])  # the lock expired: whatever that run left unfinished is ended now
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
    active = coldsnap.active_districts()
    cold = frozenset(s.user_id for s in sh if s.district in active)
    return build_instance(wh, sh, data.volunteers(), data.bundles({w.user_id for w in wh}), data.requests({s.user_id for s in sh}), now,
                          cold)


def start(trigger: RunTrigger, now: datetime | None = None, only_shelters: set[str] | None = None) -> dict:
    """`only_shelters`: a cold-snap run covers only the islands holding that district's shelters (FR-7.6)."""
    now = now or _now()
    run_id = new_run_id(now)
    held = take_lock(run_id, now)
    if held:
        # shortcut: the plan retries a locked run 10 min later via a one-off EventBridge schedule; for now the
        # caller (scheduler or admin) gets "locked" and the next scheduled run picks the work up.
        log.info(json.dumps({"event": "run_locked", "runId": run_id, "heldBy": held, "trigger": trigger}))
        return {"runId": None, "status": "locked", "heldBy": held}
    rows_written = False
    try:
        inst = _read_instance(now)
        max_shelters = int(DEFAULTS["allocation/island_max_shelters"])
        plan = build_islands(inst, max_shelters)
        if only_shelters is not None:
            plan.islands = [i for i in plan.islands if i.shelters & only_shelters]
            plan.left_out = [s for s in plan.left_out if s in only_shelters]
            plan.cut_pairs = [p for p in plan.cut_pairs if p[1] in only_shelters]
        bins = batch(plan.islands, max_shelters)
        _put_run(
            AgentRun(
                run_id=run_id, instance=RUN, trigger=trigger, started_at=now, instances=len(bins), running=len(bins),
                left_out=plan.left_out, cut_pairs=plan.cut_pairs,
                status=RunStatus.RUNNING if bins else RunStatus.COMMITTED, finished_at=None if bins else now,
            )
        )
        rows_written = True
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
    except Exception:
        if not rows_written:
            release_lock(run_id)
        # shortcut: a crash while writing instance rows leaves the run to the lock TTL; rare at hackathon size.
        raise
    for n in range(1, len(bins) + 1):
        instance = f"instance#{n}"
        try:
            _sqs().send_message(QueueUrl=os.environ["ALLOCATION_QUEUE_URL"], MessageBody=json.dumps({"runId": run_id, "instance": instance}))
        except Exception:
            # Instances already sent keep running; unsent ones fail and count down, so the run still finishes,
            # releases the lock and hands over (or ends failed if nothing was sent).
            log.exception(json.dumps({"event": "fanout_failed", "runId": run_id, "instance": instance}))
            for m in range(n, len(bins) + 1):
                _finish_safely(_get_run(run_id, f"instance#{m}"), RunStatus.FAILED, "allocation message could not be sent")
            return {"runId": run_id, "status": "started", "instances": n - 1}
    log.info(json.dumps({"event": "run_started", "runId": run_id, "instances": len(bins), "leftOut": plan.left_out, "cutPairs": plan.cut_pairs}))
    return {"runId": run_id, "status": "started", "instances": len(bins)}


# ---------------------------------------------------------------- one instance (L13)


def run_instance(run_id: str, instance: str) -> RunStatus | None:
    row = _get_run(run_id, instance)
    if row is None:
        return None
    if row.status in DONE:
        _finish_run_if_done(run_id)  # a crash after the count-down left the run unfinished
        return None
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
        reasons = e.response.get("CancellationReasons") or []
        if not (reasons and reasons[0].get("Code") == "ConditionalCheckFailed"):
            raise  # e.g. a TransactionConflict with a sibling counting down at the same moment: let SQS retry
        _finish_run_if_done(row.run_id)  # another delivery finished this instance
        return None
    _finish_run_if_done(row.run_id)
    return status


def _finish_run_if_done(run_id: str) -> None:
    run = _get_run(run_id, RUN)
    if run and run.running == 0 and run.status == RunStatus.RUNNING:
        _finish_run(run_id)
    elif run and run.status in DONE:
        release_lock(run_id)  # a crash between the final flip and the release; conditional on our runId


def _finish_run(run_id: str) -> None:
    items = db.table("AgentRuns").query(KeyConditionExpression="runId = :r", ExpressionAttributeValues={":r": run_id}, ConsistentRead=True)["Items"]
    statuses = {i["status"] for i in items if i["instance"] != RUN}
    final = RunStatus.FAILED if statuses == {RunStatus.FAILED.value} else (
        RunStatus.COMMITTED if statuses <= {RunStatus.COMMITTED.value} else RunStatus.PARTIAL)
    # Hand over, flip, then release: a crash before the flip leaves running=0 for a redelivery to finish again; a
    # crash after it leaves the lock, which a redelivery (_finish_run_if_done) or the TTL clears. So no run stays
    # "running" without a lock to reap it. A duplicate {runId} on round1 is harmless (Agent-2 only takes orders
    # not yet in Round 1).
    if final != RunStatus.FAILED and os.environ.get("ROUND1_QUEUE_URL"):  # Agent-2 arrives in build step 4
        _sqs().send_message(QueueUrl=os.environ["ROUND1_QUEUE_URL"], MessageBody=json.dumps({"runId": run_id}))
    try:
        db.table("AgentRuns").update_item(
            Key={"runId": run_id, "instance": RUN},
            UpdateExpression="SET #s = :f, finishedAt = :at",
            ConditionExpression="#s = :running",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":f": final.value, ":running": RunStatus.RUNNING.value, ":at": _now().isoformat()},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    release_lock(run_id)
    log.info(json.dumps({"event": "run_finished", "runId": run_id, "status": final}))


# ---------------------------------------------------------------- give-up paths and the backstop


def _give_up_status(row: AgentRun) -> RunStatus:
    """An instance that had started saving its plan may have written orders, so the run must still hand over."""
    return RunStatus.PARTIAL if row.status == RunStatus.COMMITTING else RunStatus.FAILED


def _finish_safely(row: AgentRun | None, status: RunStatus, error: str, tries: int = 3) -> None:
    """For give-up paths: a sibling's count-down can conflict, so retry briefly, and never raise."""
    for attempt in range(tries):
        try:
            if row is not None:
                _finish(row, status, [], error=error)
            return
        except Exception:
            log.exception(json.dumps({"event": "finish_retry", "runId": getattr(row, "run_id", None), "attempt": attempt}))
            time.sleep(0.2 * (attempt + 1))


def _finish_run_safely(run_id: str) -> None:
    try:
        _finish_run_if_done(run_id)
    except Exception:
        log.exception(json.dumps({"event": "finish_run_failed", "runId": run_id}))


def reap(run_id: str) -> None:
    """Backstop when a run's lock expired (a Lambda timeout or out-of-memory on the last receive, or a give-up path
    that itself failed): end its unfinished instances and finish the run, so no run row stays "running"."""
    try:
        items = db.table("AgentRuns").query(KeyConditionExpression="runId = :r", ExpressionAttributeValues={":r": run_id}, ConsistentRead=True)["Items"]
        for item in items:
            if item["instance"] != RUN and item["status"] not in DONE:
                row = AgentRun.model_validate(db.from_ddb(item))
                _finish_safely(row, _give_up_status(row), "lock expired before this instance finished")
        _finish_run_if_done(run_id)
        log.info(json.dumps({"event": "run_reaped", "runId": run_id}))
    except Exception:
        log.exception(json.dumps({"event": "reap_failed", "runId": run_id}))  # never blocks the new run


# ---------------------------------------------------------------- Lambda entry points


def start_handler(event, _context):
    """EventBridge Scheduler (05:00 / 17:00 IST) or the admin "run now" button, invoked asynchronously."""
    shelters = event.get("shelters")
    return start(RunTrigger(event.get("trigger", RunTrigger.SCHEDULED)), only_shelters=set(shelters) if shelters else None)


def instance_handler(event, _context):
    """allocation queue; failures are reported per message so one bad instance doesn't redeliver the rest."""
    failures = []
    for record in event.get("Records", []):
        body = json.loads(record["body"])
        try:
            run_instance(body["runId"], body["instance"])
        except Exception as e:
            log.exception(json.dumps({"event": "instance_error", **body}))
            if int(record.get("attributes", {}).get("ApproximateReceiveCount", 1)) >= MAX_RECEIVES:
                # Last try before the dead-letter queue: end the instance as failed so the run still finishes.
                row = _get_run(body["runId"], body["instance"])
                if row is not None and row.status not in DONE:
                    _finish_safely(row, _give_up_status(row), f"{type(e).__name__}: {e}"[:1000])
                else:
                    _finish_run_safely(body["runId"])
                continue  # if this still failed, the next run's lock takeover reaps the run (reap)
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
