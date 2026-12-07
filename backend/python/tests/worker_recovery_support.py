"""Failure-window scenarios reusable with memory and PostgreSQL repositories."""

import asyncio
import threading
import time

import pytest

from graph_service.application.cancellation import CancellationToken
from graph_service.db.async_utils import run_blocking
from graph_service.kafka import AnalysisWorker, MockKafkaTransport
from tests.storage_contract import start, cancel, result
from tests.worker_storage_support import CountingAnalysisService, wait_until


class RepositoryProxy:
    def __init__(self, repository):
        self.repository = repository

    def __getattr__(self, name):
        return getattr(self.repository, name)


class GatedRailService(CountingAnalysisService):
    def __init__(self, gate, cooperative=True):
        super().__init__()
        self.rail_gate = gate
        self.cooperative = cooperative
        self.rail_started = threading.Event()

    def run_analysis(self, request, token):
        if request.transport_mode == "rail":
            self.rail_started.set()
            while not self.rail_gate.wait(timeout=0.01):
                if self.cooperative:
                    token.check_cancelled()
            if not self.cooperative:
                return super().run_analysis(request, CancellationToken())
        return super().run_analysis(request, token)


async def close_worker(worker, task):
    await worker.stop()
    await asyncio.gather(task, return_exceptions=True)


def sent_results(transport):
    return [m for _, m in transport.get_sent_messages("analysis.results") if m["type"] == "RESULT"]


async def storage_failure_cancels_sibling_promptly(repository, reopen=None):
    class BrokenRoadStorage(RepositoryProxy):
        def complete_branch(self, envelope, command_id):
            if envelope.transport_type == "road":
                raise OSError("Road storage write failed")
            return self.repository.complete_branch(envelope, command_id)

    gate = threading.Event()
    service = GatedRailService(gate)
    transport = MockKafkaTransport()
    worker = AnalysisWorker(transport, BrokenRoadStorage(repository), service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    command = start()
    try:
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(service.rail_started.is_set, task)
        # Must fail while the sibling remains gated, rather than waiting for its completion.
        await wait_until(task.done)
        with pytest.raises(OSError):
            await task
        assert transport.get_committed_messages() == []
        assert sent_results(transport) == []
        job = await run_blocking(repository.get_job, command.job_id)
        assert job["cancel_requested_at"] is None
        assert not any(b["status"] in {"failed", "canceled"} for b in job["branches"])
    finally:
        gate.set()
        await close_worker(worker, task)


async def replay_after_crash(repository, command, expected_ids, reopen):
    repository = reopen() if reopen else repository
    transport = MockKafkaTransport()
    service = CountingAnalysisService()
    worker = AnalysisWorker(transport, repository, service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    try:
        await wait_until(lambda: expected_ids <= {m["message_id"] for m in sent_results(transport)}, task)
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(lambda: len(transport.get_committed_messages()) == 1, task)
        assert service.calls == []
        assert {m["message_id"] for m in sent_results(transport)} == expected_ids
    finally:
        await close_worker(worker, task)


async def crash_after_commit_before_send(repository, reopen=None):
    class CrashAfterCommit(RepositoryProxy):
        def complete_branch(self, envelope, command_id):
            self.repository.complete_branch(envelope, command_id)
            raise OSError("Process lost after COMMIT, before publishing")

    class OfflineResultTransport(MockKafkaTransport):
        async def send(self, topic, key, value):
            if value["type"] == "RESULT":
                raise ConnectionError("Publish boundary closed")
            await super().send(topic, key, value)

    command = start()
    command.payload["transports"] = ["road"]
    transport = OfflineResultTransport()
    worker = AnalysisWorker(transport, CrashAfterCommit(repository), CountingAnalysisService(), outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    try:
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(task.done)
        with pytest.raises(OSError):
            await task
        assert transport.get_committed_messages() == []
        assert sent_results(transport) == []
    finally:
        await close_worker(worker, task)
    events = await run_blocking(repository.response_events, command.job_id, command.message_id)
    assert len(events) == 1 and events[0].delivery_status == "pending"
    await replay_after_crash(repository, command, {events[0].message_id}, reopen)


async def crash_after_send_before_delivery_mark(repository, reopen=None):
    class CrashBeforeMark(RepositoryProxy):
        def mark_event_sent(self, job_id, message_id):
            event = next(e for e in self.repository.get_events(job_id) if e.message_id == message_id)
            if event.envelope["type"] == "RESULT":
                raise OSError("Process lost after Kafka accepted the event")
            return self.repository.mark_event_sent(job_id, message_id)

    command = start()
    command.payload["transports"] = ["road"]
    transport = MockKafkaTransport()
    worker = AnalysisWorker(transport, CrashBeforeMark(repository), CountingAnalysisService(), outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    try:
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(task.done)
        with pytest.raises(OSError):
            await task
        assert len(sent_results(transport)) == 1
        assert transport.get_committed_messages() == []
    finally:
        await close_worker(worker, task)
    original = sent_results(transport)[0]
    events = await run_blocking(repository.response_events, command.job_id, command.message_id)
    assert events[0].delivery_status == "pending"
    assert events[0].envelope == original
    await replay_after_crash(repository, command, {original["message_id"]}, reopen)


async def restart_after_one_transport_completed(repository, reopen=None):
    gate = threading.Event()
    service = GatedRailService(gate)
    transport = MockKafkaTransport()
    worker = AnalysisWorker(transport, repository, service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    command = start()
    try:
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(lambda: service.rail_started.is_set() and len(sent_results(transport)) == 1, task)
        road_id = sent_results(transport)[0]["message_id"]
        assert transport.get_committed_messages() == []
        await worker.stop()
    finally:
        gate.set()
        await close_worker(worker, task)
    job = await run_blocking(repository.get_job, command.job_id)
    assert {b["transport_type"]: b["status"] for b in job["branches"]} == {"road": "completed", "rail": "running"}
    assert job["cancel_requested_at"] is None
    repository = reopen() if reopen else repository
    next_transport = MockKafkaTransport()
    next_service = CountingAnalysisService()
    next_worker = AnalysisWorker(next_transport, repository, next_service, outbox_interval=0.01)
    next_task = asyncio.create_task(next_worker.start())
    try:
        await next_transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(lambda: len(next_transport.get_committed_messages()) == 1, next_task)
        assert next_service.calls == ["rail"]
        results = sent_results(next_transport)
        assert {m["transport_type"] for m in results} == {"road", "rail"}
        assert next(m for m in results if m["transport_type"] == "road")["message_id"] == road_id
        job = await run_blocking(repository.get_job, command.job_id)
        rail = next(b for b in job["branches"] if b["transport_type"] == "rail")
        assert rail["attempt_count"] == 2
    finally:
        await close_worker(next_worker, next_task)


async def cancel_partial_job_and_replay_after_restart(repository, reopen=None):
    gate = threading.Event()
    service = GatedRailService(gate, cooperative=False)
    transport = MockKafkaTransport()
    worker = AnalysisWorker(transport, repository, service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    command = start()
    try:
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(lambda: service.rail_started.is_set() and len(sent_results(transport)) == 1, task)
        stop = cancel(command)
        await transport.put_test_command("analysis.commands", command.job_id, stop.to_dict())
        await wait_until(lambda: len(transport.get_committed_messages()) == 2, task)
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(lambda: len(transport.get_committed_messages()) == 3, task)
        gate.set()
        await wait_until(lambda: not worker._active_tasks, task)
        assert len(sent_results(transport)) == 1  # No late rail result or replayed road result.
        canceled = [m for _, m in transport.get_sent_messages("analysis.results") if m["payload"]["status"] == "canceled"]
        assert len(canceled) == 2 and canceled[0]["message_id"] == canceled[1]["message_id"]
        cancel_id = canceled[0]["message_id"]
    finally:
        gate.set()
        await close_worker(worker, task)
    repository = reopen() if reopen else repository
    next_transport = MockKafkaTransport()
    next_service = CountingAnalysisService()
    next_worker = AnalysisWorker(next_transport, repository, next_service, outbox_interval=0.01)
    next_task = asyncio.create_task(next_worker.start())
    try:
        await next_transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(lambda: len(next_transport.get_committed_messages()) == 1, next_task)
        assert next_service.calls == []
        assert sent_results(next_transport) == []
        messages = next_transport.get_sent_messages("analysis.results")
        assert len(messages) == 1 and messages[0][1]["message_id"] == cancel_id
        job = await run_blocking(repository.get_job, command.job_id)
        assert {b["transport_type"]: b["status"] for b in job["branches"]} == {"road": "completed", "rail": "canceled"}
    finally:
        await close_worker(next_worker, next_task)


async def early_cancel_survives_worker_restart(repository, reopen=None):
    command = start()
    stop = cancel(command)
    await run_blocking(repository.accept_cancel, stop)
    repository = reopen() if reopen else repository
    transport = MockKafkaTransport()
    service = CountingAnalysisService()
    worker = AnalysisWorker(transport, repository, service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    try:
        await wait_until(lambda: bool(transport.get_sent_messages("analysis.results")), task)
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(lambda: len(transport.get_committed_messages()) == 1, task)
        assert service.calls == []
        job = await run_blocking(repository.get_job, command.job_id)
        assert job["request_payload"] is None and job["branches"] == []
        events = [m for _, m in transport.get_sent_messages("analysis.results")]
        assert {m["payload"]["status"] for m in events} == {"canceled"}
        assert len({m["message_id"] for m in events}) == 1
    finally:
        await close_worker(worker, task)


async def failing_first_page_does_not_starve_later_events(repository, reopen=None):
    commands = []
    for _ in range(5):
        command = start()
        command.payload["transports"] = ["road"]
        commands.append(command)
        await run_blocking(repository.accept_start, command)
        await run_blocking(repository.start_branch, command.job_id, "road", command.message_id)
        await run_blocking(repository.complete_branch, result(command, "road"), command.message_id)

    class SmallPageRepository(RepositoryProxy):
        def pending_events(self, limit=100, after_sequence=0):
            return self.repository.pending_events(min(limit, 2), after_sequence=after_sequence)

    class PartiallyOfflineTransport(MockKafkaTransport):
        async def send(self, topic, key, value):
            if key != commands[-1].job_id:
                raise ConnectionError("Earlier jobs remain undeliverable")
            await super().send(topic, key, value)

    transport = PartiallyOfflineTransport()
    service = CountingAnalysisService()
    worker = AnalysisWorker(transport, SmallPageRepository(repository), service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    try:
        await wait_until(lambda: len(sent_results(transport)) == 1, task)
        assert sent_results(transport)[0]["job_id"] == commands[-1].job_id
        assert service.calls == []
        assert transport.get_committed_messages() == []
    finally:
        await close_worker(worker, task)


RECOVERY_SCENARIOS = [
    storage_failure_cancels_sibling_promptly,
    crash_after_commit_before_send,
    crash_after_send_before_delivery_mark,
    restart_after_one_transport_completed,
    cancel_partial_job_and_replay_after_restart,
    early_cancel_survives_worker_restart,
    failing_first_page_does_not_starve_later_events,
]
