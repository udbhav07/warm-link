"""Saves one order and reserves its stock in one transaction (FR-7.2, FR-7.3c, plan §2.1a step 8).

DynamoDB refuses a transaction that touches the same item twice, so changes are grouped per item first: one update
per bundle and one per request, each carrying all its quantity changes and conditions. The order is created only if
absent, so a retry of the same saved plan skips orders already written.
"""

from dataclasses import dataclass
from enum import StrEnum

from botocore.exceptions import ClientError

from warmlink.shared import db
from warmlink.shared.enums import RequestStatus
from warmlink.shared.models import Order, Request


TRANSIENT = {"TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded", "RequestLimitExceeded"}


class Outcome(StrEnum):
    SAVED = "saved"
    ALREADY_SAVED = "already_saved"  # a retry found it written: counts as saved
    SKIPPED = "skipped"  # stock or open quantity changed since planning; pieces stay Open


@dataclass
class Grouped:
    bundles: dict[tuple[str, str], int]  # (warehouseId, bundleId) -> qty
    requests: dict[tuple[str, str], dict[int, int]]  # (shelterId, requestId) -> {line_no: qty}


def group(order: Order) -> Grouped:
    bundles: dict[tuple[str, str], int] = {}
    requests: dict[tuple[str, str], dict[int, int]] = {}
    for line in order.lines:
        bk = (order.warehouse_id, line.bundle_id)
        bundles[bk] = bundles.get(bk, 0) + line.qty
        lines = requests.setdefault((order.shelter_id, line.request_id), {})
        lines[line.line_no] = lines.get(line.line_no, 0) + line.qty
    return Grouped(bundles, requests)


def _request_update(request: Request, take: dict[int, int]) -> dict | None:
    """Absolute new values, guarded by the version read; None if the request can't cover the order any more."""
    if request.status not in (RequestStatus.OPEN, RequestStatus.PARTLY_FULFILLED):
        return None
    sets, values, names = [], {":v": request.version, ":v1": request.version + 1}, {"#lines": "lines", "#status": "status"}
    left_total = 0
    for i, line in enumerate(request.lines):
        qty = take.get(line.line_no, 0)
        if qty > line.open_qty:
            return None
        left_total += line.open_qty - qty
        if qty:
            sets.append(f"#lines[{i}].openQty = :o{i}")
            values[f":o{i}"] = line.open_qty - qty
    if set(take) - {line.line_no for line in request.lines}:
        return None
    status = RequestStatus.FULFILLED if left_total == 0 else RequestStatus.PARTLY_FULFILLED
    values[":st"] = status.value
    return {
        "TableName": db.table("Requests").name,
        "Key": {"shelterId": request.shelter_id, "requestId": request.request_id},
        "UpdateExpression": "SET " + ", ".join([*sets, "#status = :st", "version = :v1"]),
        "ConditionExpression": "version = :v",
        "ExpressionAttributeNames": names,
        "ExpressionAttributeValues": values,
    }


def save(order: Order) -> Outcome:
    g = group(order)
    items: list[dict] = [
        {
            "Put": {
                "TableName": db.table("Orders").name,
                "Item": db.to_ddb(order.to_item()),
                "ConditionExpression": "attribute_not_exists(orderId)",
            }
        }
    ]
    for (warehouse_id, bundle_id), qty in sorted(g.bundles.items()):
        items.append(
            {
                "Update": {
                    "TableName": db.table("Bundles").name,
                    "Key": {"warehouseId": warehouse_id, "bundleId": bundle_id},
                    "UpdateExpression": "SET availableCount = availableCount - :q, reservedCount = reservedCount + :q",
                    "ConditionExpression": "availableCount >= :q",
                    "ExpressionAttributeValues": {":q": qty},
                }
            }
        )
    for (shelter_id, request_id), take in sorted(g.requests.items()):
        item = db.table("Requests").get_item(Key={"shelterId": shelter_id, "requestId": request_id}, ConsistentRead=True).get("Item")
        update = _request_update(Request.model_validate(db.from_ddb(item)), take) if item else None
        if update is None:
            return _already_saved_or(order, Outcome.SKIPPED)
        items.append({"Update": update})
    try:
        db.table("Orders").meta.client.transact_write_items(TransactItems=items)
        return Outcome.SAVED
    except ClientError as e:
        if e.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        reasons = e.response.get("CancellationReasons") or []
        if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
            return Outcome.ALREADY_SAVED
        if any(r.get("Code") in TRANSIENT for r in reasons):
            raise  # nothing changed; the SQS retry resumes the saved plan instead of skipping the order
        return _already_saved_or(order, Outcome.SKIPPED)


def _already_saved_or(order: Order, outcome: Outcome) -> Outcome:
    exists = db.table("Orders").get_item(Key={"orderId": order.order_id}, ConsistentRead=True).get("Item")
    return Outcome.ALREADY_SAVED if exists else outcome
