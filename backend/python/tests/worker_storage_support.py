"""Deterministic worker scenarios shared by memory and PostgreSQL integration tests."""

import asyncio
import time

import networkx as nx
from shapely.geometry import LineString

from graph_service.db.async_utils import run_blocking
from graph_service.domain.models import AnalysisResponse, AnalysisStatus
from graph_service.kafka import AnalysisWorker, MockKafkaTransport
from tests.storage_contract import start


class CountingAnalysisService:
    def __init__(self, gate=None):
        self.calls = []
        self.gate = gate

    def run_analysis(self, request, token):
        self.calls.append(request.transport_mode)
        while self.gate is not None and not self.gate.is_set():
            token.check_cancelled()
            time.sleep(0.01)
        token.check_cancelled()
        graph = nx.MultiDiGraph() if request.transport_mode == "road" else nx.MultiGraph()
        graph.graph["transport_mode"] = request.transport_mode
        object_type = "intersection" if request.transport_mode == "road" else "rail_node"
        graph.add_node("n1", x=2.0, y=1.0, object_type=object_type)
        graph.add_node("n2", x=4.0, y=3.0, object_type=object_type)
        attributes = dict(length=100.0, length_m=100.0, transport_mode=request.transport_mode,
                          geometry=LineString([(2.0, 1.0), (4.0, 3.0)]))
        if request.transport_mode == "road":
            attributes["edge_type"] = "road"
        graph.add_edge("n1", "n2", **attributes)
        return AnalysisResponse(status=AnalysisStatus.SUCCESS.value, graph_object=graph)


async def wait_until(predicate, task=None, timeout=4):
    async with asyncio.timeout(timeout):
        while not predicate():
            if task is not None and task.done():
                task.result()
                raise AssertionError("Worker stopped unexpectedly")
            await asyncio.sleep(0.01)


async def exercise_worker_roundtrip(repository):
    class InspectingTransport(MockKafkaTransport):
        async def send(self, topic, key, value):
            if value["type"] == "RESULT":
                events = await run_blocking(repository.get_events, key)
                saved = next(e for e in events if e.message_id == value["message_id"])
                assert saved.delivery_status == "pending"
                assert saved.envelope == value
            await super().send(topic, key, value)

    transport = InspectingTransport()
    service = CountingAnalysisService()
    worker = AnalysisWorker(transport, repository, service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    command = start()
    results = lambda: [m for _, m in transport.get_sent_messages("analysis.results") if m["type"] == "RESULT"]
    try:
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(lambda: len(results()) == 2 and len(transport.get_committed_messages()) == 1, task)
        original_ids = {m["message_id"] for m in results()}
        assert sorted(service.calls) == ["rail", "road"]
        await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
        await wait_until(lambda: len(results()) == 4 and len(transport.get_committed_messages()) == 2, task)
        assert {m["message_id"] for m in results()} == original_ids
        assert sorted(service.calls) == ["rail", "road"]
        return command.job_id
    finally:
        await worker.stop()
        await asyncio.gather(task, return_exceptions=True)
