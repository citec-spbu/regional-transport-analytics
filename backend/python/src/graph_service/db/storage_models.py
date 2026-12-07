"""Values and validation shared by the durable memory and PostgreSQL repositories."""

import copy
import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from graph_service.kafka.schemas import KafkaEnvelope, StartCommandPayload


class CommandConflict(ValueError):
    """An existing message_id was reused with different content."""


class InvalidRequest(ValueError):
    def __init__(self, message: str, code: str = "invalid_parameters"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class CommandReceipt:
    disposition: str  # accepted, duplicate, canceled, rejected
    command_status: str  # received, handled, rejected; independent of Kafka delivery
    reason: str | None = None


@dataclass(frozen=True)
class StoredEvent:
    message_id: str
    job_id: str
    event_key: str
    delivery_status: str
    envelope: dict[str, Any]
    sequence_no: int

    @classmethod
    def from_row(cls, row: dict) -> "StoredEvent":
        return cls(
            str(row["message_id"]), str(row["job_id"]), row["event_key"],
            row["delivery_status"], copy.deepcopy(row["envelope"]), row["sequence_no"],
        )


def identifier(value: Any) -> str:
    result = uuid.UUID(str(value))
    if result.int == 0:
        raise ValueError("Identifiers must be nonzero UUIDs")
    return str(result)


def json_copy(value: Any) -> Any:
    """Reject non-JSON values and nonfinite numbers; detach caller-owned objects."""
    return json.loads(json.dumps(value, allow_nan=False, sort_keys=True))


def digest(value: Any) -> str:
    encoded = json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def command_data(envelope: KafkaEnvelope, expected_type: str) -> dict:
    data = json_copy(envelope.to_dict())
    data["message_id"] = identifier(data["message_id"])
    data["job_id"] = identifier(data["job_id"])
    if data["type"] != expected_type or not isinstance(data["payload"], dict):
        raise ValueError(f"Expected a {expected_type} command with an object payload")
    return data


def canonical_request(payload: dict) -> dict:
    try:
        request = StartCommandPayload.from_dict(payload)
        if any(not isinstance(mode, str) for mode in request.transports):
            raise ValueError("Transport types must be strings")
        try:
            request.validate_transports()
        except ValueError as exc:
            raise InvalidRequest(str(exc), "unsupported_transport") from exc
        west, south, east, north = request.area.to_bounds()
        return json_copy({
            "area": {
                "first_point": {"latitude": south, "longitude": west},
                "second_point": {"latitude": north, "longitude": east},
            },
            "transports": sorted(set(request.transports)),
            "facilities": request.facilities or [],
        })
    except InvalidRequest:
        raise
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise InvalidRequest(str(exc)) from exc


def result_data(envelope: KafkaEnvelope) -> dict:
    data = json_copy(envelope.to_dict())
    data["message_id"] = identifier(data["message_id"])
    data["job_id"] = identifier(data["job_id"])
    payload = data["payload"]
    if (data["type"] != "RESULT" or not isinstance(data.get("transport_type"), str)
            or data["transport_type"] not in {"road", "rail"}
            or not isinstance(payload, dict) or payload.get("status") not in {"completed", "failed"}):
        raise ValueError("Expected a terminal RESULT for road or rail")
    error = payload.get("error")
    if error is not None and (not isinstance(error, dict)
            or not isinstance(error.get("code"), str) or not isinstance(error.get("message"), str)):
        raise ValueError("Result error must contain string code and message")
    if payload["status"] == "failed" and error is None:
        raise ValueError("A failed result must include an error")
    return data
