"""Durable-storage contract emulated in memory for offline tests (not persistent)."""

import copy
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from graph_service.db.storage_models import StoredEvent
from graph_service.db.worker_repository import WorkerRepository


def now():
    return datetime.now(timezone.utc)


class MemorySession:
    def __init__(self, owner, job):
        self.owner, self.job = owner, job
        self.job_id = job["job_id"]

    def register_command(self, command, checksum):
        key = command["message_id"]
        if key in self.owner.commands:
            return self.owner.commands[key], False
        row = dict(message_id=key, job_id=self.job_id, command_type=command["type"],
                   envelope=copy.deepcopy(command), envelope_hash=checksum, status="received",
                   rejection_reason=None, created_at=now(), updated_at=now())
        self.owner.commands[key] = row
        return row, True

    def commands(self):
        return [c for c in self.owner.commands.values() if c["job_id"] == self.job_id]

    def set_command_status(self, message_id, status, reason=None):
        self.owner.commands[message_id].update(status=status, rejection_reason=reason, updated_at=now())

    def set_request(self, payload, checksum):
        self.job.update(request_payload=copy.deepcopy(payload), request_hash=checksum, updated_at=now())

    def set_canceled(self):
        self.job.update(cancel_requested_at=self.job["cancel_requested_at"] or now(), updated_at=now())

    def branches(self):
        return sorted([b for (job, _), b in self.owner.branches.items() if job == self.job_id],
                      key=lambda b: b["transport_type"])

    def add_branch(self, transport):
        self.owner.branches.setdefault((self.job_id, transport), dict(
            job_id=self.job_id, transport_type=transport, status="queued", attempt_count=0,
            error_code=None, error_message=None, created_at=now(), updated_at=now(), started_at=None, finished_at=None,
        ))

    def update_branch(self, transport, **values):
        self.owner.branches[self.job_id, transport].update(values, updated_at=now())

    def events(self):
        return sorted([e for (job, _), e in self.owner.events.items() if job == self.job_id],
                      key=lambda e: e["sequence_no"])

    def add_event(self, key, envelope, command_id):
        if (self.job_id, key) not in self.owner.events:
            if any(e["message_id"] == envelope["message_id"] for e in self.owner.events.values()):
                raise ValueError("Event message_id must be unique")
            self.owner.sequence += 1
            self.owner.events[self.job_id, key] = dict(
                message_id=envelope["message_id"], job_id=self.job_id, source_command_id=command_id,
                transport_type=envelope.get("transport_type"), event_key=key, event_type=envelope["type"],
                envelope=copy.deepcopy(envelope), delivery_status="pending", sequence_no=self.owner.sequence,
                created_at=now(), sent_at=None, last_error=None,
            )
        return self.owner.events[self.job_id, key]

    def set_delivery(self, key, status, error=None):
        row = self.owner.events[self.job_id, key]
        row.update(delivery_status=status, last_error=error)
        if status == "sent":
            row["sent_at"] = now()


class MemoryWorkerRepository(WorkerRepository):
    """New transactional interface, separate from the legacy MemoryJobRepository."""

    def __init__(self):
        self.lock = threading.RLock()
        self.jobs, self.commands, self.branches, self.events = {}, {}, {}, {}
        self.sequence = 0

    @contextmanager
    def _session(self, job_id, create=False):
        with self.lock:
            snapshot = copy.deepcopy((self.jobs, self.commands, self.branches, self.events))
            try:
                if create and job_id not in self.jobs:
                    self.jobs[job_id] = dict(job_id=job_id, request_payload=None, request_hash=None,
                                            cancel_requested_at=None, created_at=now(), updated_at=now())
                job = self.jobs.get(job_id)
                yield MemorySession(self, job) if job is not None else None
            except BaseException:
                self.jobs, self.commands, self.branches, self.events = snapshot
                raise

    def pending_events(self, limit=100, after_sequence=0):
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if not isinstance(after_sequence, int) or isinstance(after_sequence, bool) or after_sequence < 0:
            raise ValueError("after_sequence must be a nonnegative integer")
        with self.lock:
            rows = sorted([e for e in self.events.values() if e["delivery_status"] == "pending" and e["sequence_no"] > after_sequence],
                          key=lambda e: e["sequence_no"])
            return [StoredEvent.from_row(row) for row in rows[:limit]]
