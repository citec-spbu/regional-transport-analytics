"""Transactional worker storage contract; not wired into AnalysisWorker yet.

Business operations are shared by both backends. A session owns one job lock and
one transaction; no operation here publishes to Kafka or acknowledges offsets.
"""

import copy
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import ContextManager, Protocol

from graph_service.db.storage_models import (
    CommandConflict, CommandReceipt, InvalidRequest, StoredEvent,
    canonical_request, command_data, digest, identifier, result_data,
)
from graph_service.kafka.schemas import KafkaEnvelope

TERMINAL = {"completed", "failed", "canceled"}


class JobSession(Protocol):
    job: dict

    def register_command(self, command: dict, checksum: str) -> tuple[dict, bool]: ...
    def commands(self) -> list[dict]: ...
    def set_command_status(self, message_id: str, status: str, reason: str | None = None) -> None: ...
    def set_request(self, payload: dict, checksum: str) -> None: ...
    def set_canceled(self) -> None: ...
    def branches(self) -> list[dict]: ...
    def add_branch(self, transport: str) -> None: ...
    def update_branch(self, transport: str, **values) -> None: ...
    def events(self) -> list[dict]: ...
    def add_event(self, key: str, envelope: dict, command_id: str) -> dict: ...
    def set_delivery(self, key: str, status: str, error: str | None = None) -> None: ...


class WorkerRepository(ABC):
    @abstractmethod
    def _session(self, job_id: str, create: bool = False) -> ContextManager[JobSession | None]: ...

    @abstractmethod
    def pending_events(self, limit: int = 100, after_sequence: int = 0) -> list[StoredEvent]: ...

    @staticmethod
    def _register(session: JobSession, data: dict) -> tuple[dict, bool]:
        command, inserted = session.register_command(data, digest(data))
        if str(command["job_id"]) != data["job_id"] or command["envelope_hash"] != digest(data):
            raise CommandConflict("message_id is already registered with different content")
        return command, inserted

    @staticmethod
    def _receipt(command: dict, disposition: str) -> CommandReceipt:
        return CommandReceipt(disposition, command["status"], command.get("rejection_reason"))

    @staticmethod
    def _refresh_commands(session: JobSession) -> None:
        branches = session.branches()
        if session.job["cancel_requested_at"] is not None or (branches and all(b["status"] in TERMINAL for b in branches)):
            for command in session.commands():
                if command["status"] == "received":
                    session.set_command_status(str(command["message_id"]), "handled")

    @staticmethod
    def _replay(session: JobSession, validation_key: str | None = None) -> None:
        canceled = session.job["cancel_requested_at"] is not None
        for event in session.events():
            key = event["event_key"]
            selected = key == "cancel" if canceled else (
                key == validation_key if validation_key else key.startswith("terminal:")
            )
            if selected and event["delivery_status"] == "sent":
                session.set_delivery(key, "pending")

    def accept_start(self, envelope: KafkaEnvelope) -> CommandReceipt:
        data = command_data(envelope, "START")
        with self._session(data["job_id"], create=True) as session:
            command, inserted = self._register(session, data)
            if command["status"] == "rejected":
                self._replay(session, "validation:" + data["message_id"])
                return self._receipt(command, "rejected")
            if session.job["cancel_requested_at"] is not None:
                session.set_command_status(data["message_id"], "handled")
                self._replay(session)
                return CommandReceipt("canceled", "handled")
            # An invalid first command has already produced a terminal rejection.
            if any(e["event_key"].startswith("validation:") for e in session.events()):
                session.set_command_status(data["message_id"], "rejected", "job_already_rejected")
                return CommandReceipt("rejected", "rejected", "job_already_rejected")
            try:
                payload = canonical_request(data["payload"])
            except InvalidRequest as exc:
                session.set_command_status(data["message_id"], "rejected", exc.code)
                if session.job["request_payload"] is None:
                    event = KafkaEnvelope.create(data["job_id"], "RESULT", {
                        "status": "failed", "graph": None, "metrics": [],
                        "error": {"code": exc.code, "message": str(exc)},
                    })
                    session.add_event("validation:" + data["message_id"], event.to_dict(), data["message_id"])
                return CommandReceipt("rejected", "rejected", exc.code)
            checksum = digest(payload)
            previous = session.job["request_hash"]
            if previous is not None and previous != checksum:
                session.set_command_status(data["message_id"], "rejected", "request_conflict")
                return CommandReceipt("rejected", "rejected", "request_conflict")
            if previous is None:
                session.set_request(payload, checksum)
                for transport in payload["transports"]:
                    session.add_branch(transport)
            else:
                self._replay(session)
            self._refresh_commands(session)
            command = next(c for c in session.commands() if str(c["message_id"]) == data["message_id"])
            return self._receipt(command, "accepted" if inserted and previous is None else "duplicate")

    @staticmethod
    def _start_command(session: JobSession, command_id: str) -> dict:
        command = next((c for c in session.commands() if str(c["message_id"]) == command_id), None)
        if command is None or command["command_type"] != "START" or command["status"] == "rejected":
            raise ValueError("An accepted START command for this job is required")
        return command

    def start_branch(self, job_id: str, transport: str, command_id: str) -> bool:
        """Allow running→running recovery; caller prevents concurrent duplicate work."""
        job_id, command_id = identifier(job_id), identifier(command_id)
        with self._session(job_id) as session:
            if session is None:
                raise KeyError("Unknown job")
            self._start_command(session, command_id)
            branch = next((b for b in session.branches() if b["transport_type"] == transport), None)
            if branch is None:
                raise KeyError("Unknown transport branch")
            if session.job["cancel_requested_at"] is not None or branch["status"] in TERMINAL:
                return False
            session.update_branch(transport, status="running", started_at=datetime.now(timezone.utc),
                                  attempt_count=branch["attempt_count"] + 1)
            event = KafkaEnvelope.create(job_id, "STATUS", {"status": "running"}, transport_type=transport)
            session.add_event("running:" + transport, event.to_dict(), command_id)
            return True

    def complete_branch(self, envelope: KafkaEnvelope, command_id: str) -> StoredEvent | None:
        data, command_id = result_data(envelope), identifier(command_id)
        with self._session(data["job_id"]) as session:
            if session is None:
                raise KeyError("Unknown job")
            self._start_command(session, command_id)
            if session.job["cancel_requested_at"] is not None:
                return None
            transport = data["transport_type"]
            branch = next((b for b in session.branches() if b["transport_type"] == transport), None)
            if branch is None:
                raise KeyError("Unknown transport branch")
            key = "terminal:" + transport
            existing = next((e for e in session.events() if e["event_key"] == key), None)
            if existing is not None:
                return StoredEvent.from_row(existing)
            if branch["status"] != "running":
                raise ValueError("A branch must be running before it completes")
            error = data["payload"].get("error") or {}
            session.update_branch(transport, status=data["payload"]["status"],
                                  finished_at=datetime.now(timezone.utc), error_code=error.get("code"),
                                  error_message=error.get("message"))
            event = session.add_event(key, data, command_id)
            for pending in session.events():
                if pending["event_key"] == "running:" + transport and pending["delivery_status"] == "pending":
                    session.set_delivery(pending["event_key"], "superseded")
            self._refresh_commands(session)
            return StoredEvent.from_row(event)

    def accept_cancel(self, envelope: KafkaEnvelope) -> CommandReceipt:
        data = command_data(envelope, "CANCEL")
        with self._session(data["job_id"], create=True) as session:
            _, inserted = self._register(session, data)
            session.set_canceled()
            for branch in session.branches():
                if branch["status"] not in TERMINAL:
                    session.update_branch(branch["transport_type"], status="canceled", finished_at=datetime.now(timezone.utc))
            for event in session.events():
                if event["event_key"] != "cancel" and event["delivery_status"] == "pending":
                    session.set_delivery(event["event_key"], "superseded")
            event = KafkaEnvelope.create(data["job_id"], "STATUS", {"status": "canceled"})
            session.add_event("cancel", event.to_dict(), data["message_id"])
            self._replay(session)
            self._refresh_commands(session)
            return CommandReceipt("accepted" if inserted else "duplicate", "handled")

    def get_job(self, job_id: str) -> dict | None:
        with self._session(identifier(job_id)) as session:
            if session is None:
                return None
            snapshot = copy.deepcopy({**session.job, "branches": session.branches(), "commands": session.commands()})
            for row in [snapshot, *snapshot["branches"], *snapshot["commands"]]:
                for key in ("job_id", "message_id"):
                    if key in row:
                        row[key] = str(row[key])
            return snapshot

    def get_events(self, job_id: str) -> list[StoredEvent]:
        with self._session(identifier(job_id)) as session:
            return [StoredEvent.from_row(e) for e in session.events()] if session else []

    def _delivery(self, job_id: str, message_id: str, status: str, error: str | None = None) -> bool:
        with self._session(identifier(job_id)) as session:
            if session is None:
                return False
            event = next((e for e in session.events() if str(e["message_id"]) == identifier(message_id)), None)
            if event is None or event["delivery_status"] != "pending":
                return False
            session.set_delivery(event["event_key"], status, error)
            return True

    def mark_event_sent(self, job_id: str, message_id: str) -> bool:
        return self._delivery(job_id, message_id, "sent")

    def record_send_error(self, job_id: str, message_id: str, error: str) -> bool:
        return self._delivery(job_id, message_id, "pending", str(error)[:2000])

    def response_events(self, job_id: str, command_id: str) -> list[StoredEvent]:
        command_id = identifier(command_id)
        with self._session(identifier(job_id)) as session:
            if session is None:
                return []
            command = next((c for c in session.commands() if str(c["message_id"]) == command_id), None)
            if command is None:
                return []
            if command["status"] == "rejected":
                keys = {"validation:" + command_id}
            elif session.job["cancel_requested_at"] is not None:
                keys = {"cancel"}
            else:
                keys = {"terminal:" + b["transport_type"] for b in session.branches()}
            return [StoredEvent.from_row(e) for e in session.events() if e["event_key"] in keys]

    def command_ready(self, job_id: str, command_id: str) -> bool:
        """DB readiness only. The worker must still coordinate/commit Kafka offsets."""
        command_id = identifier(command_id)
        with self._session(identifier(job_id)) as session:
            if session is None:
                return False
            command = next((c for c in session.commands() if str(c["message_id"]) == command_id), None)
            if command is None or command["status"] == "received":
                return False
            if command["status"] == "rejected":
                required = {"validation:" + command_id}
                events = [e for e in session.events() if e["event_key"] in required]
                return not events or all(e["delivery_status"] in {"sent", "superseded"} for e in events)
            if session.job["cancel_requested_at"] is not None:
                required = {"cancel"}
            else:
                branches = session.branches()
                if not branches or any(b["status"] not in TERMINAL for b in branches):
                    return False
                required = {"terminal:" + b["transport_type"] for b in branches}
            sent = {e["event_key"] for e in session.events() if e["delivery_status"] == "sent"}
            return required <= sent
