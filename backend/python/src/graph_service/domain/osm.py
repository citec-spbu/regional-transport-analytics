"""Validation of successful Overpass responses before caching or consuming them."""

import json


def validate_overpass_response(payload):
    if (not isinstance(payload, dict) or not isinstance(payload.get("elements"), list)
            or payload.get("remark") or payload.get("error")
            or any(not isinstance(element, dict) for element in payload["elements"])):
        raise ValueError("Expected a successful Overpass response with an array of element objects")
    for element in payload["elements"]:
        if element.get("type") in {"node", "way", "relation"}:
            if not isinstance(element.get("id"), int) or isinstance(element.get("id"), bool):
                raise ValueError("OSM nodes, ways and relations must have integer identifiers")
    # Python's JSON decoder can accept NaN/Infinity; PostgreSQL JSONB cannot.
    json.dumps(payload, allow_nan=False)
