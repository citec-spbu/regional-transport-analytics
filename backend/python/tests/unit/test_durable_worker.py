import asyncio
import threading
import unittest
from unittest.mock import patch

from graph_service.config import StorageSettings
from graph_service.db.async_utils import run_blocking
from graph_service.db.memory_worker_repository import MemoryWorkerRepository
from graph_service.db.migrate import MigrationError
from graph_service.db.runtime import open_worker_repository
from graph_service.kafka import AnalysisWorker, MockKafkaTransport
from graph_service.kafka.schemas import KafkaEnvelope
from tests.storage_contract import start, result
from tests.worker_storage_support import CountingAnalysisService, exercise_worker_roundtrip, wait_until


class TestDurableWorker(unittest.IsolatedAsyncioTestCase):
    async def test_store_before_send_and_replay_both_transports(self):
        await exercise_worker_roundtrip(MemoryWorkerRepository())

    async def test_replay_saved_road_and_calculate_only_rail(self):
        repository = MemoryWorkerRepository()
        command = start()
        repository.accept_start(command)
        repository.start_branch(command.job_id, "road", command.message_id)
        saved = repository.complete_branch(result(command, "road"), command.message_id)
        repository.mark_event_sent(saved.job_id, saved.message_id)
        transport = MockKafkaTransport()
        service = CountingAnalysisService()
        worker = AnalysisWorker(transport, repository, service)
        task = asyncio.create_task(worker.start())
        try:
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(lambda: len(transport.get_committed_messages()) == 1, task)
            events = [m for _, m in transport.get_sent_messages("analysis.results") if m["type"] == "RESULT"]
            self.assertEqual(service.calls, ["rail"])
            self.assertEqual({m["transport_type"] for m in events}, {"road", "rail"})
            self.assertIn(saved.message_id, {m["message_id"] for m in events})
        finally:
            await worker.stop()
            await asyncio.gather(task, return_exceptions=True)

    async def test_active_duplicate_waits_for_both_input_offsets(self):
        gate = threading.Event()
        service = CountingAnalysisService(gate)
        transport = MockKafkaTransport()
        worker = AnalysisWorker(transport, analysis_service=service)
        task = asyncio.create_task(worker.start())
        command = start()
        try:
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(lambda: len(service.calls) == 2, task)
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(lambda: len(worker._contexts.get(command.job_id, [])) == 2, task)
            offsets = [ctx.offset for _, ctx in worker._contexts[command.job_id]]
            self.assertEqual(transport.get_committed_messages(), [])
            gate.set()
            await wait_until(lambda: len(transport.get_committed_messages()) >= 1 and not worker._contexts, task)
            self.assertEqual(sorted(service.calls), ["rail", "road"])
            self.assertEqual(transport.get_committed_messages()[-1].offset, max(offsets))
        finally:
            gate.set()
            await worker.stop()
            await asyncio.gather(task, return_exceptions=True)

    async def test_storage_failure_is_not_an_analysis_failure(self):
        class FailingRepository(MemoryWorkerRepository):
            def complete_branch(self, *args):
                raise OSError("Storage unavailable")

        transport = MockKafkaTransport()
        worker = AnalysisWorker(transport, FailingRepository(), CountingAnalysisService())
        task = asyncio.create_task(worker.start())
        try:
            command = start()
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(task.done)
            with self.assertRaises(OSError):
                await task
            self.assertEqual(transport.get_committed_messages(), [])
            self.assertFalse(any(m["type"] == "RESULT" for _, m in transport.get_sent_messages("analysis.results")))
        finally:
            await worker.stop()
            await asyncio.gather(task, return_exceptions=True)

    async def test_result_retry_uses_the_same_saved_event(self):
        repository = MemoryWorkerRepository()
        service = CountingAnalysisService()
        allow_result = False
        attempted_ids = []

        class FailingTransport(MockKafkaTransport):
            async def send(self, topic, key, value):
                if value["type"] == "RESULT":
                    attempted_ids.append(value["message_id"])
                    if not allow_result:
                        raise ConnectionError("Broker unavailable")
                await super().send(topic, key, value)

        transport = FailingTransport()
        worker = AnalysisWorker(transport, repository, service, outbox_interval=0.01)
        task = asyncio.create_task(worker.start())
        command = start()
        command.payload["transports"] = ["road"]
        try:
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(lambda: len(attempted_ids) >= 2, task)
            self.assertEqual(transport.get_committed_messages(), [])
            self.assertEqual(len(set(attempted_ids)), 1)
            allow_result = True
            await wait_until(lambda: len(transport.get_committed_messages()) == 1, task)
            self.assertEqual(service.calls, ["road"])
        finally:
            await worker.stop()
            await asyncio.gather(task, return_exceptions=True)

    async def test_shutdown_preserves_unfinished_work_without_user_cancel(self):
        gate = threading.Event()
        repository = MemoryWorkerRepository()
        service = CountingAnalysisService(gate)
        transport = MockKafkaTransport()
        worker = AnalysisWorker(transport, repository, service)
        task = asyncio.create_task(worker.start())
        command = start()
        try:
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(lambda: len(service.calls) == 2, task)
            await worker.stop()
            job = repository.get_job(command.job_id)
            self.assertIsNone(job["cancel_requested_at"])
            self.assertEqual({b["status"] for b in job["branches"]}, {"running"})
            self.assertEqual(transport.get_committed_messages(), [])
        finally:
            gate.set()
            await worker.stop()
            await asyncio.gather(task, return_exceptions=True)

    async def test_malformed_uuid_is_discarded_without_database_rows(self):
        repository = MemoryWorkerRepository()
        transport = MockKafkaTransport()
        worker = AnalysisWorker(transport, repository, CountingAnalysisService())
        task = asyncio.create_task(worker.start())
        try:
            command = KafkaEnvelope.create("bad-job-id", "START", {})
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(lambda: len(transport.get_committed_messages()) == 1, task)
            self.assertEqual(repository.jobs, {})
        finally:
            await worker.stop()
            await asyncio.gather(task, return_exceptions=True)

    async def test_commit_retry_does_not_resend_or_recalculate_result(self):
        attempts = []

        class FlakyCommitTransport(MockKafkaTransport):
            async def commit(self, ctx):
                attempts.append(ctx.offset)
                if len(attempts) == 1:
                    self_case.assertNotIn((ctx.topic, ctx.partition), worker.offset_tracker._last_committed_offset)
                    raise ConnectionError("Temporary commit failure")
                await super().commit(ctx)

        self_case = self
        transport = FlakyCommitTransport()
        service = CountingAnalysisService()
        worker = AnalysisWorker(transport, analysis_service=service)
        task = asyncio.create_task(worker.start())
        command = start()
        command.payload["transports"] = ["road"]
        try:
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(lambda: bool(worker.offset_tracker._last_committed_offset), task)
            self.assertEqual(len(attempts), 2)
            self.assertEqual(attempts[0], attempts[1])
            self.assertEqual(service.calls, ["road"])
            self.assertEqual(len([m for _, m in transport.get_sent_messages("analysis.results") if m["type"] == "RESULT"]), 1)
        finally:
            await worker.stop()
            await asyncio.gather(task, return_exceptions=True)

    async def test_final_commit_failure_stops_without_false_confirmation(self):
        class FailingCommitTransport(MockKafkaTransport):
            async def commit(self, ctx):
                raise ConnectionError("Commit unavailable")

        transport = FailingCommitTransport()
        worker = AnalysisWorker(transport, analysis_service=CountingAnalysisService())
        task = asyncio.create_task(worker.start())
        command = start()
        command.payload["transports"] = ["road"]
        try:
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(task.done)
            with self.assertRaises(ConnectionError):
                await task
            self.assertEqual(worker.offset_tracker._last_committed_offset, {})
            self.assertEqual(transport.get_committed_messages(), [])
            self.assertEqual(len(worker.repository.response_events(command.job_id, command.message_id)), 1)
        finally:
            await worker.stop()
            await asyncio.gather(task, return_exceptions=True)

    async def test_startup_sends_saved_pending_result_without_recalculation(self):
        repository = MemoryWorkerRepository()
        command = start()
        repository.accept_start(command)
        repository.start_branch(command.job_id, "road", command.message_id)
        saved = repository.complete_branch(result(command, "road"), command.message_id)
        transport = MockKafkaTransport()
        service = CountingAnalysisService()
        worker = AnalysisWorker(transport, repository, service)
        task = asyncio.create_task(worker.start())
        try:
            await wait_until(lambda: any(m["type"] == "RESULT" for _, m in transport.get_sent_messages("analysis.results")), task)
            self.assertEqual(service.calls, [])
            event = next(m for _, m in transport.get_sent_messages("analysis.results") if m["type"] == "RESULT")
            self.assertEqual(event["message_id"], saved.message_id)
            self.assertEqual(transport.get_committed_messages(), [])  # No input context was received in this process.
        finally:
            await worker.stop()
            await asyncio.gather(task, return_exceptions=True)


class TestStorageLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_memory_mode_does_not_open_a_pool(self):
        with patch("graph_service.db.runtime.create_pool", side_effect=AssertionError("Unexpected pool")):
            async with open_worker_repository(StorageSettings(backend="memory")) as repository:
                self.assertIsInstance(repository, MemoryWorkerRepository)

    async def test_schema_failure_closes_pool_without_fallback(self):
        class Pool:
            closed = False
            def open(self): pass
            def wait(self, **kwargs): pass
            def close(self): self.closed = True

        pool = Pool()
        with patch("graph_service.db.runtime.create_pool", return_value=pool), \
             patch("graph_service.db.runtime.check_schema", side_effect=MigrationError("Outdated schema")):
            with self.assertRaises(MigrationError):
                async with open_worker_repository(StorageSettings(backend="postgres", dsn="unused")):
                    self.fail("Must not yield a memory fallback")
        self.assertTrue(pool.closed)

    async def test_cancelled_thread_call_finishes_before_resources_can_close(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()

        def blocking_operation():
            entered.set()
            release.wait(timeout=3)
            finished.set()

        task = asyncio.create_task(run_blocking(blocking_operation))
        try:
            await wait_until(entered.is_set)
            task.cancel()
            await asyncio.sleep(0.01)
            self.assertFalse(task.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(finished.is_set())
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
