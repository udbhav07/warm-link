"""L6 inventory: add, list, edit and delete bundles (FR-4.1 to FR-4.6).

Bundle IDs are unique across the whole system (FR-4.3). The Bundles table is keyed by warehouse, so uniqueness is a
`bundle#<id>` claim row in Config, written in the same transaction as the bundle.
Edit and delete need every piece Available; the write itself re-checks that, so a bundle reserved by Agent-1 in the
meantime is never changed under it.
"""

from datetime import UTC, datetime

from botocore.exceptions import ClientError

from warmlink.shared import api, db
from warmlink.shared.config import mid_piece_weight_kg
from warmlink.shared.http import ApiError
from warmlink.shared.ids import new_bundle_id
from warmlink.shared.models import Bundle, User

UNTOUCHED = "availableCount = #count"  # FR-4.6: every piece still Available
NOT_EDITABLE = ApiError(409, "not_editable", "Some pieces are already in an order, so this bundle can't be changed.")


def _clean_type(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def create(user: User, body: api.CreateBundleRequest) -> Bundle:
    client = db.table("Bundles").meta.client
    for _ in range(5):  # 31^6 IDs; a collision is rare, a retry is enough
        bundle = Bundle(
            warehouse_id=user.user_id,
            bundle_id=new_bundle_id(),
            category=body.category,
            size=body.size,
            other_description=body.other_description,
            type=_clean_type(body.type),
            count=body.count,
            available_count=body.count,
            # shortcut: mid-range weight until the estimator (L11, build step 3) replaces it.
            piece_weight_kg=mid_piece_weight_kg(body.category),
            created_at=datetime.now(UTC),
        )
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": db.table("Config").name,
                            "Item": {"pk": f"bundle#{bundle.bundle_id}", "warehouseId": user.user_id},
                            "ConditionExpression": "attribute_not_exists(pk)",
                        }
                    },
                    {"Put": {"TableName": db.table("Bundles").name, "Item": db.to_ddb(bundle.to_item())}},
                ]
            )
            return bundle
        except ClientError as e:
            if e.response["Error"]["Code"] != "TransactionCanceledException":
                raise
    raise ApiError(503, "busy", "Couldn't assign a bundle ID. Try again.")


def list_for(user: User, category: str | None = None, size: str | None = None, type_: str | None = None) -> list[Bundle]:
    table, items, kwargs = db.table("Bundles"), [], {"KeyConditionExpression": "warehouseId = :w", "ExpressionAttributeValues": {":w": user.user_id}}
    while True:
        page = table.query(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    bundles = [Bundle.model_validate(db.from_ddb(i)) for i in items]
    want_type = (type_ or "").strip().lower()
    return sorted(
        (
            b
            for b in bundles
            if (not category or b.category == category)
            and (not size or b.size == size)
            and (not want_type or want_type in (b.type or "").lower())
        ),
        key=lambda b: b.created_at,
        reverse=True,
    )


def _get(user: User, bundle_id: str) -> Bundle:
    item = db.table("Bundles").get_item(Key={"warehouseId": user.user_id, "bundleId": bundle_id}).get("Item")
    if not item:
        raise ApiError(404, "not_found", "No such bundle in your warehouse.")
    return Bundle.model_validate(db.from_ddb(item))


def edit(user: User, bundle_id: str, body: api.PatchBundleRequest) -> Bundle:
    old = _get(user, bundle_id)
    if not old.editable:
        raise NOT_EDITABLE
    same_kind = old.category == body.category
    new = Bundle.model_validate(
        old.model_dump()
        | {
            "category": body.category,
            "size": body.size,
            "other_description": body.other_description,
            "type": _clean_type(body.type),
            "count": body.count,
            "available_count": body.count,
            "piece_weight_kg": old.piece_weight_kg if same_kind else mid_piece_weight_kg(body.category),
        }
    )
    try:
        db.table("Bundles").put_item(
            Item=db.to_ddb(new.to_item()),
            ConditionExpression=f"{UNTOUCHED} AND #count = :old",
            ExpressionAttributeNames={"#count": "count"},
            ExpressionAttributeValues={":old": old.count},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise NOT_EDITABLE from None
        raise
    return new


def delete(user: User, bundle_id: str) -> None:
    _get(user, bundle_id)
    try:
        db.table("Bundles").meta.client.transact_write_items(
            TransactItems=[
                {
                    "Delete": {
                        "TableName": db.table("Bundles").name,
                        "Key": {"warehouseId": user.user_id, "bundleId": bundle_id},
                        "ConditionExpression": UNTOUCHED,
                        "ExpressionAttributeNames": {"#count": "count"},
                    }
                },
                {"Delete": {"TableName": db.table("Config").name, "Key": {"pk": f"bundle#{bundle_id}"}}},
            ]
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "TransactionCanceledException":
            raise NOT_EDITABLE from None
        raise
