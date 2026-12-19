"""Agent-1 run orchestration: lock, fan-out, resumable instances, hand-over to Agent-2 (plan §2.1a, FR-7.3c)."""

import json
from datetime import timedelta

import boto3
import pytest

from conftest import ASSIGNMENT_NOW as NOW
from warmlink.allocation import run as runs
from warmlink.shared import db
from warmlink.shared.enums import RunStatus, RunTrigger


@pytest.fixture
def queues(seeded, monkeypatch):
    sqs = boto3.client("sqs", region_name="ap-south-1")
    urls = {name: sqs.create_queue(QueueName=name)["QueueUrl"] for name in ("allocation", "round1")}
    monkeypatch.setenv("ALLOCATION_QUEUE_URL", urls["allocation"])
    monkeypatch.setenv("ROUND1_QUEUE_URL", urls["round1"])
    monkeypatch.setattr(runs, "_sqs", lambda: sqs)

    def drain(name):
        msgs = sqs.receive_message(QueueUrl=urls[name], MaxNumberOfMessages=10).get("Messages", [])
        for m in msgs:
            sqs.delete_message(QueueUrl=urls[name], ReceiptHandle=m["ReceiptHandle"])
        return [json.loads(m["Body"]) for m in msgs]

    return drain


def orders_saved() -> list[dict]:
    return db.table("Orders").scan()["Items"]


def test_a_full_run_saves_orders_and_hands_over_to_agent2(queues):
    started = runs.start(RunTrigger.MANUAL, NOW)
    assert started["status"] == "started" and started["instances"] == 1
    [msg] = queues("allocation")
    assert runs.run_instance(msg["runId"], msg["instance"]) == RunStatus.COMMITTED
    assert len(orders_saved()) == 8
    assert all(o["orderId"].startswith(f"{msg['runId']}#1#") for o in orders_saved())
    run = runs._get_run(msg["runId"], "run")
    assert run.status == RunStatus.COMMITTED and run.running == 0 and run.left_out == ["S6"]
    assert queues("round1") == [{"runId": msg["runId"]}]
    assert not db.table("Config").get_item(Key={"pk": runs.LOCK_KEY}).get("Item")  # lock released


def test_a_second_run_waits_for_the_lock(queues):
    first = runs.start(RunTrigger.SCHEDULED, NOW)
    second = runs.start(RunTrigger.COLD_SNAP, NOW)
    assert second == {"runId": None, "status": "locked", "heldBy": first["runId"]}


def test_an_expired_lock_is_taken_over(queues):
    runs.take_lock("crashed", NOW - timedelta(hours=3))
    assert runs.start(RunTrigger.SCHEDULED, NOW)["status"] == "started"


def test_a_redelivered_message_does_nothing_twice(queues):
    runs.start(RunTrigger.SCHEDULED, NOW)
    [msg] = queues("allocation")
    runs.run_instance(msg["runId"], msg["instance"])
    queues("round1")
    assert runs.run_instance(msg["runId"], msg["instance"]) is None
    assert len(orders_saved()) == 8 and queues("round1") == []


def test_a_crash_mid_save_resumes_the_saved_plan(queues, monkeypatch):
    runs.start(RunTrigger.SCHEDULED, NOW)
    [msg] = queues("allocation")
    real_save, calls = runs.save, {"n": 0}

    def crash_after_three(order):
        calls["n"] += 1
        if calls["n"] == 4:
            raise RuntimeError("Lambda timed out")
        return real_save(order)

    monkeypatch.setattr(runs, "save", crash_after_three)
    with pytest.raises(RuntimeError):
        runs.run_instance(msg["runId"], msg["instance"])
    assert len(orders_saved()) == 3
    assert runs._get_run(msg["runId"], msg["instance"]).status == RunStatus.COMMITTING

    # Stock changes before the retry; a fresh plan would differ, the resumed one must not.
    monkeypatch.setattr(runs, "save", real_save)
    monkeypatch.setattr(runs, "plan_instance", lambda *a, **k: pytest.fail("re-planned instead of resuming"))
    assert runs.run_instance(msg["runId"], msg["instance"]) == RunStatus.COMMITTED
    assert len(orders_saved()) == 8


def test_a_run_with_nothing_to_do_finishes_at_once(ddb, monkeypatch):
    monkeypatch.setenv("ALLOCATION_QUEUE_URL", "unused")
    result = runs.start(RunTrigger.SCHEDULED, NOW)
    assert result["instances"] == 0
    assert runs._get_run(result["runId"], "run").status == RunStatus.COMMITTED
    assert not db.table("Config").get_item(Key={"pk": runs.LOCK_KEY}).get("Item")


def test_the_sqs_handler_reports_failures_per_message(queues, monkeypatch):
    monkeypatch.setattr(runs, "run_instance", lambda r, i: (_ for _ in ()).throw(RuntimeError("boom")) if i == "bad" else None)
    event = {"Records": [{"messageId": "1", "body": json.dumps({"runId": "x", "instance": "ok"})},
                         {"messageId": "2", "body": json.dumps({"runId": "x", "instance": "bad"})}]}
    assert runs.instance_handler(event, None) == {"batchItemFailures": [{"itemIdentifier": "2"}]}


def test_a_transaction_conflict_is_retried_not_treated_as_finished(queues, monkeypatch):
    from botocore.exceptions import ClientError

    runs.start(RunTrigger.SCHEDULED, NOW)
    [msg] = queues("allocation")
    real = db.table("AgentRuns").meta.client.transact_write_items
    conflict = ClientError({"Error": {"Code": "TransactionCanceledException"},
                            "CancellationReasons": [{"Code": "None"}, {"Code": "TransactionConflict"}]}, "TransactWriteItems")
    calls = {"n": 0}

    def flaky(**kw):
        counting_down = any(op["Update"]["Key"].get("instance") == "run" for op in kw["TransactItems"] if "Update" in op)
        if counting_down and not calls["n"]:
            calls["n"] += 1
            raise conflict
        return real(**kw)

    monkeypatch.setattr(db.table("AgentRuns").meta.client, "transact_write_items", flaky)
    with pytest.raises(ClientError):
        runs.run_instance(msg["runId"], msg["instance"])
    assert runs._get_run(msg["runId"], "run").running == 1  # not counted down, not lost
    assert runs.run_instance(msg["runId"], msg["instance"]) == RunStatus.COMMITTED  # the SQS retry finishes it
    assert runs._get_run(msg["runId"], "run").status == RunStatus.COMMITTED


def test_a_crash_after_the_count_down_is_finished_on_redelivery(queues, monkeypatch):
    runs.start(RunTrigger.SCHEDULED, NOW)
    [msg] = queues("allocation")
    real, crash = runs._finish_run, {"once": True}

    def finish_then_crash(run_id):
        if crash.pop("once", False):
            raise RuntimeError("timed out")
        real(run_id)

    monkeypatch.setattr(runs, "_finish_run", finish_then_crash)
    with pytest.raises(RuntimeError):
        runs.run_instance(msg["runId"], msg["instance"])
    assert runs._get_run(msg["runId"], "run").status == RunStatus.RUNNING
    assert runs.run_instance(msg["runId"], msg["instance"]) is None
    assert runs._get_run(msg["runId"], "run").status == RunStatus.COMMITTED
    assert len(queues("round1")) == 1
    assert not db.table("Config").get_item(Key={"pk": runs.LOCK_KEY}).get("Item")


def test_a_poison_message_fails_its_instance_on_the_last_receive(queues, monkeypatch):
    runs.start(RunTrigger.SCHEDULED, NOW)
    [msg] = queues("allocation")
    monkeypatch.setattr(runs, "_read_instance", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad row")))
    record = lambda n: {"messageId": "m", "body": json.dumps(msg), "attributes": {"ApproximateReceiveCount": str(n)}}
    assert runs.instance_handler({"Records": [record(1)]}, None) == {"batchItemFailures": [{"itemIdentifier": "m"}]}
    assert runs.instance_handler({"Records": [record(3)]}, None) == {"batchItemFailures": []}
    assert runs._get_run(msg["runId"], msg["instance"]).status == RunStatus.FAILED
    assert runs._get_run(msg["runId"], "run").status == RunStatus.FAILED
    assert queues("round1") == []  # a failed run has no orders to hand over
    assert not db.table("Config").get_item(Key={"pk": runs.LOCK_KEY}).get("Item")


def test_a_fanout_failure_fails_unsent_instances_and_the_run_still_finishes(queues, monkeypatch):
    class Flaky:
        def send_message(self, **kw):
            raise RuntimeError("sqs down")

    monkeypatch.setattr(runs, "_sqs", lambda: Flaky())
    result = runs.start(RunTrigger.SCHEDULED, NOW)
    assert result["instances"] == 0
    run = runs._get_run(result["runId"], "run")
    assert run.status == RunStatus.FAILED and run.running == 0
    assert not db.table("Config").get_item(Key={"pk": runs.LOCK_KEY}).get("Item")


def test_a_throttled_save_is_retried_not_skipped(queues, monkeypatch):
    from botocore.exceptions import ClientError

    from warmlink.allocation import commit

    runs.start(RunTrigger.SCHEDULED, NOW)
    [msg] = queues("allocation")
    throttled = ClientError({"Error": {"Code": "TransactionCanceledException"},
                             "CancellationReasons": [{"Code": "None"}, {"Code": "ThrottlingError"}]}, "TransactWriteItems")
    client = db.table("Orders").meta.client
    real = client.transact_write_items
    monkeypatch.setattr(client, "transact_write_items", lambda **kw: (_ for _ in ()).throw(throttled))
    with pytest.raises(ClientError):
        runs.run_instance(msg["runId"], msg["instance"])
    monkeypatch.setattr(client, "transact_write_items", real)
    assert runs.run_instance(msg["runId"], msg["instance"]) == RunStatus.COMMITTED  # nothing skipped
    assert commit.TRANSIENT >= {"ThrottlingError", "TransactionConflict"}


def test_a_partial_fanout_still_finishes_and_hands_over(queues, monkeypatch):
    """Two instances; the first message is sent, the second fails. The sent one finishes, the run hands over."""
    real_batch, real_sqs = runs.batch, runs._sqs()
    monkeypatch.setattr(runs, "batch", lambda islands, n: real_batch(islands, n) * 2)  # same island twice
    sent = {"n": 0}

    class OneThenDown:
        def send_message(self, **kw):
            sent["n"] += 1
            if sent["n"] > 1:
                raise RuntimeError("sqs down")
            return real_sqs.send_message(**kw)

    monkeypatch.setattr(runs, "_sqs", lambda: OneThenDown())
    result = runs.start(RunTrigger.SCHEDULED, NOW)
    assert result["instances"] == 1
    monkeypatch.setattr(runs, "_sqs", lambda: real_sqs)
    [msg] = queues("allocation")
    assert runs.run_instance(msg["runId"], msg["instance"]) == RunStatus.COMMITTED
    run = runs._get_run(result["runId"], "run")
    assert run.status == RunStatus.PARTIAL and run.running == 0  # one instance failed to start
    assert queues("round1") == [{"runId": result["runId"]}]


def test_a_poisoned_committing_instance_ends_partial_and_still_hands_over(queues, monkeypatch):
    runs.start(RunTrigger.SCHEDULED, NOW)
    [msg] = queues("allocation")
    real_save, calls = runs.save, {"n": 0}

    def save_then_break(order):
        calls["n"] += 1
        if calls["n"] > 2:
            raise ValueError("bad item")
        return real_save(order)

    monkeypatch.setattr(runs, "save", save_then_break)
    record = {"messageId": "m", "body": json.dumps(msg), "attributes": {"ApproximateReceiveCount": "3"}}
    assert runs.instance_handler({"Records": [record]}, None) == {"batchItemFailures": []}
    assert runs._get_run(msg["runId"], msg["instance"]).status == RunStatus.PARTIAL
    assert runs._get_run(msg["runId"], "run").status == RunStatus.PARTIAL
    assert queues("round1") == [{"runId": msg["runId"]}]  # the 2 saved orders still reach Agent-2


def test_last_receive_finishes_a_run_left_at_zero(queues, monkeypatch):
    """Receive 3 itself fails inside run_instance; the handler's give-up branch must still finish the run."""
    runs.start(RunTrigger.SCHEDULED, NOW)
    [msg] = queues("allocation")
    real = runs._finish_run
    monkeypatch.setattr(runs, "_finish_run", lambda run_id: (_ for _ in ()).throw(RuntimeError("sqs down")))
    record = lambda n: {"messageId": "m", "body": json.dumps(msg), "attributes": {"ApproximateReceiveCount": str(n)}}
    assert runs.instance_handler({"Records": [record(1)]}, None)["batchItemFailures"]  # counted down, then crashed
    fails = {"left": 1}

    def fail_once_more(run_id):  # run_instance's own retry fails; the handler's _finish_run_safely succeeds
        if fails["left"]:
            fails["left"] -= 1
            raise RuntimeError("sqs down")
        real(run_id)

    monkeypatch.setattr(runs, "_finish_run", fail_once_more)
    assert runs.instance_handler({"Records": [record(3)]}, None) == {"batchItemFailures": []}
    assert runs._get_run(msg["runId"], "run").status == RunStatus.COMMITTED


def test_a_crash_between_the_final_flip_and_the_release_is_cleared_on_redelivery(queues, monkeypatch):
    runs.start(RunTrigger.SCHEDULED, NOW)
    [msg] = queues("allocation")
    real = runs.release_lock
    monkeypatch.setattr(runs, "release_lock", lambda run_id: (_ for _ in ()).throw(RuntimeError("timed out")))
    with pytest.raises(RuntimeError):
        runs.run_instance(msg["runId"], msg["instance"])
    assert runs._get_run(msg["runId"], "run").status == RunStatus.COMMITTED  # flipped first
    monkeypatch.setattr(runs, "release_lock", real)
    assert runs.run_instance(msg["runId"], msg["instance"]) is None
    assert not db.table("Config").get_item(Key={"pk": runs.LOCK_KEY}).get("Item")


def test_taking_over_an_expired_lock_reaps_the_stuck_run(queues):
    from datetime import timedelta

    stuck = runs.start(RunTrigger.SCHEDULED, NOW)  # its message is never processed (say, timed out 3 times)
    queues("allocation")
    later = runs.start(RunTrigger.SCHEDULED, NOW + timedelta(hours=3))
    assert later["status"] == "started"
    old = runs._get_run(stuck["runId"], "run")
    assert old.status == RunStatus.FAILED and old.running == 0
