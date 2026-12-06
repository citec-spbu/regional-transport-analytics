"""Opt-in real Go DTO/validator check; does not emulate its validation in Python."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from graph_service.kafka import AnalysisWorker, MockKafkaTransport
from tests.storage_contract import start, cancel
from tests.worker_recovery_support import close_worker
from tests.worker_storage_support import CountingAnalysisService, wait_until


async def produce_events():
    class Service(CountingAnalysisService):
        fail = False
        def run_analysis(self, request, token):
            if self.fail:
                raise RuntimeError("Intentional calculation failure")
            return super().run_analysis(request, token)

    service = Service()
    transport = MockKafkaTransport()
    worker = AnalysisWorker(transport, analysis_service=service, outbox_interval=0.01)
    task = asyncio.create_task(worker.start())
    valid = start()
    invalid = start(payload={})
    unsupported = start()
    unsupported.payload["transports"] = ["sea"]
    stop = cancel(start())
    failure = start()
    failure.payload["transports"] = ["road"]
    try:
        for count, command in enumerate([valid, invalid, unsupported, stop, failure], start=1):
            service.fail = command is failure
            await transport.put_test_command("analysis.commands", command.job_id, command.to_dict())
            await wait_until(lambda: len(transport.get_committed_messages()) == count, task)
        return [message for _, message in transport.get_sent_messages("analysis.results")]
    finally:
        await close_worker(worker, task)


@pytest.mark.go_contract
@pytest.mark.skipif(os.getenv("WORKER_RUN_GO_CONTRACT") != "1", reason="Opt in with WORKER_RUN_GO_CONTRACT=1; requires the project's Go toolchain")
def test_python_events_decode_and_validate_in_real_go_consumer(tmp_path):
    go = shutil.which("go")
    assert go is not None, "Install the Go toolchain required by orchestrator-service/go.mod"
    python_root = Path(__file__).resolve().parents[2]
    go_root = python_root.parent / "orchestrator-service"
    assert (go_root / "go.mod").is_file(), "The sibling Go checkout is required"
    events = asyncio.run(produce_events())
    fixture = tmp_path / "python-events.json"
    fixture.write_text(json.dumps(events, allow_nan=False), encoding="utf-8")
    overlay = tmp_path / "overlay.json"
    virtual_test = go_root / "internal/controller/kafka/python_worker_contract_test.go"
    source_test = python_root / "tests/compat/go_inbox_contract_test.go"
    overlay.write_text(json.dumps({"Replace": {str(virtual_test): str(source_test)}}), encoding="utf-8")
    # -mod=readonly alone does not isolate all checksum-file writes.
    module_copy = tmp_path / "probe.mod"
    shutil.copyfile(go_root / "go.mod", module_copy)
    if (go_root / "go.sum").is_file():
        shutil.copyfile(go_root / "go.sum", module_copy.with_suffix(".sum"))
    environment = {
        **os.environ,
        "GOTOOLCHAIN": "local",
        "GOWORK": "off",
        "GOCACHE": str(tmp_path / "go-build-cache"),
        "PYTHON_WORKER_EVENT_FIXTURE": str(fixture),
    }
    completed = subprocess.run(
        [go, "test", "-mod=readonly", "-modfile", str(module_copy), "-overlay", str(overlay),
         "-run", "^TestPythonWorkerContract$", "-count=1", "./internal/controller/kafka"],
        cwd=go_root, env=environment, capture_output=True, text=True, timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
