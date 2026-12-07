import asyncio
from unittest.mock import patch

from graph_service.application.build_graph import TerritoryAnalysisService
from graph_service.db.errors import OsmCacheStorageError
from graph_service.kafka import AnalysisWorker, MockKafkaTransport
from tests.rail_cache_contract import overpass_response
from tests.storage_contract import start
from tests.worker_storage_support import wait_until
from tests.worker_recovery_support import close_worker, sent_results


async def exercise_worker_cache(repository, cache, storage_dir):
    class CountingService(TerritoryAnalysisService):
        calls = 0
        def run_analysis(self, request, token=None):
            self.calls += 1
            return super().run_analysis(request, token)

    service = CountingService(str(storage_dir), osm_cache=cache)
    transport = MockKafkaTransport()
    worker = AnalysisWorker(transport, repository, service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    with patch("graph_service.config.config.data_dir", str(storage_dir)), \
         patch("graph_service.config.config.osm_offline_mode", False), \
         patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
        try:
            commands = [start(), start()]  # Different jobs: cache reuse, not replay of a ready result.
            for count, command in enumerate(commands, start=1):
                command.payload["transports"] = ["rail"]
                await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
                await wait_until(lambda: len(transport.get_committed_messages()) == count, task)
                assert network.call_count == 2
            assert service.calls == 2
            messages = sent_results(transport)
            assert len(messages) == 2
            assert {m["job_id"] for m in messages} == {c.job_id for c in commands}
            assert {m["payload"]["status"] for m in messages} == {"completed"}
        finally:
            await close_worker(worker, task)


async def exercise_cache_failure(repository, cache, storage_dir, failure):
    service = TerritoryAnalysisService(str(storage_dir), osm_cache=cache)
    transport = MockKafkaTransport()
    worker = AnalysisWorker(transport, repository, service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    command = start()
    command.payload["transports"] = ["rail"]
    with patch("graph_service.config.config.data_dir", str(storage_dir)), \
         patch("graph_service.config.config.osm_offline_mode", False), \
         patch.object(cache, failure, side_effect=OSError("Cache database unavailable")), \
         patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
        try:
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(task.done)
            try:
                await task
            except OsmCacheStorageError:
                pass
            else:
                raise AssertionError("Expected a fatal cache storage failure")
            assert transport.get_committed_messages() == []
            assert sent_results(transport) == []
            assert network.call_count == (0 if failure == "get" else 1)
        finally:
            await close_worker(worker, task)
