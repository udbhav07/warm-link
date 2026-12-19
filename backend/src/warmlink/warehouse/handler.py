"""L6 routes. Every route is for warehouse accounts only, and only ever touches the caller's own bundles."""

from warmlink.shared import api
from warmlink.shared.enums import Role
from warmlink.shared.http import ApiError, api_handler, caller, parse, respond
from warmlink.warehouse import bundles


@api_handler
def handler(event: dict) -> dict:
    user = caller(event, Role.WAREHOUSE)
    route = event["routeKey"]
    bundle_id = (event.get("pathParameters") or {}).get("id", "")
    if route == "POST /bundles":
        return respond(201, bundles.create(user, parse(event, api.CreateBundleRequest)))
    if route == "GET /bundles":
        q = event.get("queryStringParameters") or {}
        return respond(200, api.BundleList(bundles=bundles.list_for(user, q.get("category"), q.get("size"), q.get("type"))))
    if route == "PATCH /bundles/{id}":
        return respond(200, bundles.edit(user, bundle_id, parse(event, api.PatchBundleRequest)))
    if route == "DELETE /bundles/{id}":
        bundles.delete(user, bundle_id)
        return respond(204)
    raise ApiError(404, "not_found", "No such route.")
