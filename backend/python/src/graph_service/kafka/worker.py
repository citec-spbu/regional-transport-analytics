"""Kafka worker with transactional storage and a persisted outgoing-event queue."""

import asyncio
import sys

from graph_service.application.build_graph import TerritoryAnalysisService
from graph_service.application.cancellation import CancellationToken, TaskCancelledException
from graph_service.db.async_utils import run_blocking
from graph_service.db.memory_worker_repository import MemoryWorkerRepository
from graph_service.db.storage_models import CommandConflict, identifier, command_data
from graph_service.db.worker_repository import TERMINAL, WorkerRepository
from graph_service.kafka.analysis import calculate_result
from graph_service.kafka.consumer import CommandConsumer
from graph_service.kafka.offset_tracker import PartitionOffsetTracker
from graph_service.kafka.producer import EventProducer
from graph_service.kafka.schemas import KafkaEnvelope, StartCommandPayload
from graph_service.kafka.transport import KafkaTransportInterface


class AnalysisWorker:
    def __init__(self, transport: KafkaTransportInterface, repository: WorkerRepository | None = None,
                 analysis_service=None, outbox_interval: float = 0.1):
        if outbox_interval <= 0:
            raise ValueError("outbox_interval must be positive")
        self.transport = transport
        self.repository = repository if repository is not None else MemoryWorkerRepository()
        self.analysis_service = analysis_service if analysis_service is not None else TerritoryAnalysisService()
        self.offset_tracker = PartitionOffsetTracker()
        self.consumer = CommandConsumer(transport, offset_tracker=self.offset_tracker,
                                        complete_offset=self._commit_offset)
        self.producer = EventProducer(transport)
        self.outbox_interval = outbox_interval
        self._active_tokens = {}
        self._active_tasks = {}
        self._source_commands = {}
        self._contexts = {}
        self._job_locks = {}
        self._commit_locks = {}
        self._consumer_task = None
        self._outbox_task = None
        self._fatal_error = None
        self._fatal_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._stop_lock = asyncio.Lock()
        self._stopping = False
        self._closed = False

    def _lock(self, job_id):
        return self._job_locks.setdefault(job_id, asyncio.Lock())

    async def _db(self, function, *args, **kwargs):
        return await run_blocking(function, *args, **kwargs)

    def _fail(self, error):
        if self._fatal_error is None:
            self._fatal_error = error
            self._fatal_event.set()
            for token in list(self._active_tokens.values()):
                token.cancel()
            print(f"[-] Worker stopped by {type(error).__name__}; unfinished commands remain uncommitted", file=sys.stderr)

    async def start(self):
        if self._closed or self._consumer_task is not None:
            raise RuntimeError("Create a new worker instance to restart it")
        await self.transport.start()
        if self._stopping:
            return
        self._consumer_task = asyncio.create_task(self.consumer.start(self.handle_command))
        self._outbox_task = asyncio.create_task(self._outbox_loop())
        fatal_wait = asyncio.create_task(self._fatal_event.wait())
        try:
            done, _ = await asyncio.wait(
                [self._consumer_task, self._outbox_task, fatal_wait], return_when=asyncio.FIRST_COMPLETED,
            )
            if self._fatal_error is not None:
                raise self._fatal_error
            for task in done:
                if task is not fatal_wait and not task.cancelled():
                    await task
            if not self._stopping:
                raise RuntimeError("Worker consumer or outbox unexpectedly stopped")
        except Exception as exc:
            self._fail(exc)
            raise
        finally:
            fatal_wait.cancel()
            await asyncio.gather(fatal_wait, return_exceptions=True)

    async def stop(self):
        async with self._stop_lock:
            if self._closed:
                return
            self._stopping = True
            self._stop_event.set()
            for token in list(self._active_tokens.values()):
                token.cancel()
            await self.consumer.stop()
            if self._consumer_task is not None:
                self._consumer_task.cancel()
                await asyncio.gather(self._consumer_task, return_exceptions=True)
            # Never close the DB pool while an executor thread still uses it.
            if self._active_tasks:
                await asyncio.gather(*list(self._active_tasks.values()), return_exceptions=True)
            if self._outbox_task is not None:
                await asyncio.gather(self._outbox_task, return_exceptions=True)
            await self.transport.stop()
            self._closed = True

    async def _commit_offset(self, ctx):
        if ctx is None or self._stopping:
            return
        key = (getattr(ctx, "topic", ""), getattr(ctx, "partition", 0))
        async with self._commit_locks.setdefault(key, asyncio.Lock()):
            if self._fatal_error is not None:
                raise self._fatal_error
            candidate = await self.offset_tracker.mark_completed(ctx)
            if candidate is None:
                return
            try:
                # Retry this exact candidate. Do not mark the tracker committed before Kafka confirms.
                for attempt in range(3):
                    try:
                        await self.transport.commit(candidate)
                        break
                    except Exception:
                        if attempt == 2:
                            raise
                        await asyncio.sleep(0.05 * (2 ** attempt))
                await self.offset_tracker.confirm_committed(candidate)
            except Exception as exc:
                self._fail(exc)
                raise

    def _remember(self, job_id, message_id, ctx):
        if ctx is not None:
            self._contexts.setdefault(job_id, []).append((message_id, ctx))

    async def _finish_contexts_locked(self, job_id):
        if self._stopping or self._fatal_error is not None:
            return
        waiting = []
        for command_id, ctx in self._contexts.get(job_id, []):
            if await self._db(self.repository.command_ready, job_id, command_id):
                await self._commit_offset(ctx)
            else:
                waiting.append((command_id, ctx))
        if waiting:
            self._contexts[job_id] = waiting
        else:
            self._contexts.pop(job_id, None)

    async def _flush_job_locked(self, job_id):
        if self._stopping or self._fatal_error is not None:
            return
        events = await self._db(self.repository.get_events, job_id)
        for event in events:
            if event.delivery_status != "pending":
                continue
            try:
                await self.producer.send_event(KafkaEnvelope.from_dict(event.envelope))
            except Exception as exc:
                await self._db(self.repository.record_send_error, job_id, event.message_id, str(exc))
                # Another transport's completed result must not wait behind this one.
                continue
            await self._db(self.repository.mark_event_sent, job_id, event.message_id)
        await self._finish_contexts_locked(job_id)

    async def _outbox_loop(self):
        cursor = 0
        while not self._stopping:
            batch = await self._db(self.repository.pending_events, 100, after_sequence=cursor)
            if batch:
                cursor = batch[-1].sequence_no
                for job_id in dict.fromkeys(event.job_id for event in batch):
                    async with self._lock(job_id):
                        await self._flush_job_locked(job_id)
            else:
                cursor = 0
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.outbox_interval)
            except asyncio.TimeoutError:
                pass

    async def handle_command(self, envelope, ctx=None):
        if self._stopping:
            return
        if self._fatal_error is not None:
            raise self._fatal_error
        command_type = envelope.type.upper()
        if command_type not in {"START", "CANCEL"}:
            await self._commit_offset(ctx)
            return
        try:
            # Reject corrupt identifiers instead of inventing IDs or relaxing the SQL contract.
            envelope = KafkaEnvelope(identifier(envelope.message_id), identifier(envelope.job_id),
                                     command_type, envelope.payload, envelope.transport_type)
            envelope = KafkaEnvelope.from_dict(command_data(envelope, command_type))
        except (ValueError, TypeError) as exc:
            print(f"[!] Rejected malformed command ({type(exc).__name__})", file=sys.stderr)
            await self._commit_offset(ctx)
            return
        try:
            async with self._lock(envelope.job_id):
                if command_type == "START":
                    await self._handle_start_locked(envelope, ctx)
                else:
                    await self._db(self.repository.accept_cancel, envelope)
                    self._remember(envelope.job_id, envelope.message_id, ctx)
                    token = self._active_tokens.get(envelope.job_id)
                    if token is not None:
                        token.cancel()
                    await self._flush_job_locked(envelope.job_id)
        except CommandConflict as exc:
            print(f"[!] Rejected malformed/conflicting command ({type(exc).__name__})", file=sys.stderr)
            await self._commit_offset(ctx)
        except Exception as exc:
            self._fail(exc)
            raise

    async def _handle_start_locked(self, envelope, ctx):
        receipt = await self._db(self.repository.accept_start, envelope)
        self._remember(envelope.job_id, envelope.message_id, ctx)
        if self._stopping or self._fatal_error is not None:
            return
        if receipt.disposition in {"rejected", "canceled"}:
            await self._flush_job_locked(envelope.job_id)
            return
        if envelope.job_id not in self._active_tasks:
            job = await self._db(self.repository.get_job, envelope.job_id)
            if self._stopping or self._fatal_error is not None:
                return
            pending = [branch["transport_type"] for branch in job["branches"] if branch["status"] not in TERMINAL]
            if pending:
                payload = StartCommandPayload.from_dict(job["request_payload"])
                payload.transports = pending
                token = CancellationToken()
                self._active_tokens[envelope.job_id] = token
                self._source_commands[envelope.job_id] = envelope.message_id
                self._active_tasks[envelope.job_id] = asyncio.create_task(
                    self._run_analysis_pipeline(envelope.job_id, payload, token),
                )
        await self._flush_job_locked(envelope.job_id)

    async def _run_single_transport_pipeline(self, job_id, transport, payload, token):
        command_id = self._source_commands[job_id]
        async with self._lock(job_id):
            if self._stopping or self._fatal_error is not None:
                return None
            started = await self._db(self.repository.start_branch, job_id, transport, command_id)
            if not started:
                return transport
            await self._flush_job_locked(job_id)
        try:
            envelope = await run_blocking(calculate_result, self.analysis_service, job_id, transport, payload, token)
        except TaskCancelledException:
            if self._stopping or self._fatal_error is not None:
                return None  # Shutdown is not a user CANCEL; leave running work for redelivery.
            async with self._lock(job_id):
                job = await self._db(self.repository.get_job, job_id)
                if job["cancel_requested_at"] is None:
                    raise RuntimeError("Calculation canceled without a stored CANCEL")
                await self._flush_job_locked(job_id)
            return transport
        async with self._lock(job_id):
            if self._stopping or self._fatal_error is not None:
                return None
            await self._db(self.repository.complete_branch, envelope, command_id)
            await self._flush_job_locked(job_id)
        return transport

    async def _run_analysis_pipeline(self, job_id, payload, token):
        async def guarded_pipeline(mode):
            try:
                return await self._run_single_transport_pipeline(job_id, mode, payload, token)
            except Exception as exc:
                # Signal fatal storage/commit errors before gather waits for a slow sibling.
                self._fail(exc)
                token.cancel()
                raise

        try:
            results = await asyncio.gather(*[
                guarded_pipeline(mode) for mode in payload.transports
            ], return_exceptions=True)
            if self._stopping or self._fatal_error is not None:
                return
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            if set(results) != set(payload.transports):
                raise RuntimeError("Not every transport branch produced a stored outcome")
            async with self._lock(job_id):
                await self._finish_contexts_locked(job_id)
        except asyncio.CancelledError:
            if not self._stopping:
                self._fail(RuntimeError("An analysis task was canceled unexpectedly"))
        except Exception as exc:
            self._fail(exc)
        finally:
            self._active_tokens.pop(job_id, None)
            self._active_tasks.pop(job_id, None)
            self._source_commands.pop(job_id, None)


async def run_worker_async(mock_kafka=False):
    import signal
    from graph_service.config import config, StorageSettings
    from graph_service.db.runtime import open_worker_resources
    from graph_service.kafka.transport import AioKafkaTransport, MockKafkaTransport

    settings = StorageSettings()
    transport = MockKafkaTransport() if mock_kafka else AioKafkaTransport(
        bootstrap_servers=config.kafka.bootstrap_servers,
        group_id=config.kafka.group_id, commands_topic=config.kafka.commands_topic,
    )
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_signals = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
            installed_signals.append(sig)
        except NotImplementedError:
            pass
    try:
        async with open_worker_resources(settings, offline_mode=config.osm_offline_mode) as resources:
            print(f"[*] Worker storage: {settings.backend}")
            service = TerritoryAnalysisService(
                default_storage_dir=config.data_dir, osm_cache=resources.osm_cache,
                osm_cache_ttl_seconds=settings.osm_cache_ttl_seconds,
            )
            worker = AnalysisWorker(transport, repository=resources.repository, analysis_service=service)
            task = asyncio.create_task(worker.start())
            stop_wait = asyncio.create_task(stop_event.wait())
            try:
                done, _ = await asyncio.wait([task, stop_wait], return_when=asyncio.FIRST_COMPLETED)
                if task in done:
                    await task
                    if not stop_event.is_set():
                        raise RuntimeError("Worker stopped without a shutdown signal")
            finally:
                await worker.stop()
                stop_wait.cancel()
                await asyncio.gather(stop_wait, task, return_exceptions=True)
    finally:
        for sig in installed_signals:
            loop.remove_signal_handler(sig)


def run_worker_cli():
    import argparse
    parser = argparse.ArgumentParser(description="Python Graph Service - Kafka Analysis Worker")
    parser.add_argument("--mock-kafka", action="store_true", help="Use an in-memory Kafka transport")
    args = parser.parse_args()
    try:
        asyncio.run(run_worker_async(mock_kafka=args.mock_kafka))
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as exc:
        print(f"[-] Worker failed ({type(exc).__name__}); check storage and broker configuration", file=sys.stderr)
        sys.exit(1)
