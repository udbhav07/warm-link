"""L7 routes. Every route is for shelter accounts only, and only ever touches the caller's own requests."""

from warmlink.shared import api
from warmlink.shared.enums import Role
from warmlink.shared.http import ApiError, api_handler, caller, parse, respond
from warmlink.shelter import requests


@api_handler
def handler(event: dict) -> dict:
    user = caller(event, Role.SHELTER)
    route = event["routeKey"]
    request_id = (event.get("pathParameters") or {}).get("id", "")
    if route == "POST /requests":
        return respond(201, requests.create(user, parse(event, api.CreateRequestRequest)))
    if route == "GET /requests":
        return respond(200, api.RequestList(requests=requests.list_for(user)))
    if route == "PATCH /requests/{id}":
        return respond(200, requests.edit(user, request_id, parse(event, api.PatchRequestRequest)))
    if route == "POST /requests/{id}/cancel":
        return respond(200, requests.cancel(user, request_id))
    raise ApiError(404, "not_found", "No such route.")
