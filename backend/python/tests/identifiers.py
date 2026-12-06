"""Readable test labels mapped to deterministic UUIDs from the actual Kafka contract."""

import uuid


def uuid_for(label: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "regional-transport-tests:" + label))
