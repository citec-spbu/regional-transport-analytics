"""The same behavioral contract is exercised by memory and PostgreSQL adapters."""

import copy
import uuid

import pytest
from psycopg.errors import UniqueViolation

from graph_service.db.storage_models import CommandConflict
from graph_service.kafka.schemas import KafkaEnvelope


def start(job_id=None, message_id=None, payload=None):
    return KafkaEnvelope.create(job_id or str(uuid.uuid4()), "START", payload if payload is not None else {
        "area": {"first_point": {"latitude": 1, "longitude": 2},
                 "second_point": {"latitude": 3, "longitude": 4}},
        "transports": ["road", "rail"],
    }, message_id=message_id)


def cancel(command):
    return KafkaEnvelope.create(command.job_id, "CANCEL", {})


def result(command, mode, failed=False, message_id=None):
    payload = {"status": "failed" if failed else "completed", "graph": {"nodes": [], "edges": []}, "metrics": []}
    if failed:
        payload["error"] = {"code": "graph_build_failed", "message": "Fixture failure"}
    return KafkaEnvelope.create(command.job_id, "RESULT", payload, transport_type=mode, message_id=message_id)


class WorkerStorageContract:
    def test_equivalent_requests_and_repeated_message(self, repository):
        command = start()
        assert repository.accept_start(command).disposition == "accepted"
        assert repository.accept_start(command).disposition == "duplicate"
        alternate = copy.deepcopy(command.payload)
        alternate["area"]["first_point"], alternate["area"]["second_point"] = (
            alternate["area"]["second_point"], alternate["area"]["first_point"])
        alternate["transports"] = ["rail", "road", "road"]
        alternate["facilities"] = []
        assert repository.accept_start(start(command.job_id, payload=alternate)).disposition == "duplicate"
        job = repository.get_job(command.job_id)
        assert job["job_id"] == command.job_id
        assert len(job["branches"]) == 2
        assert len(job["commands"]) == 2
        assert not repository.command_ready(command.job_id, command.message_id)

    def test_message_id_conflict_rolls_back_new_job(self, repository):
        command = start()
        repository.accept_start(command)
        conflicting = start(message_id=command.message_id)
        with pytest.raises(CommandConflict):
            repository.accept_start(conflicting)
        assert repository.get_job(conflicting.job_id) is None
        changed = copy.deepcopy(command)
        changed.payload["facilities"] = [{"id": "different"}]
        with pytest.raises(CommandConflict):
            repository.accept_start(changed)
        assert len(repository.get_job(command.job_id)["commands"]) == 1

    def test_conflicting_new_start_does_not_fail_existing_job(self, repository):
        command = start()
        repository.accept_start(command)
        other = start(command.job_id, payload={**command.payload, "transports": ["road"]})
        receipt = repository.accept_start(other)
        assert receipt.reason == "request_conflict"
        assert repository.command_ready(other.job_id, other.message_id)
        assert repository.get_events(command.job_id) == []
        with pytest.raises(ValueError):
            repository.start_branch(command.job_id, "road", other.message_id)

    def test_invalid_first_command_is_durable_and_repeatable(self, repository):
        command = start(payload={})
        receipt = repository.accept_start(command)
        assert receipt.command_status == "rejected"
        assert repository.get_job(command.job_id)["branches"] == []
        event, = repository.response_events(command.job_id, command.message_id)
        assert event.envelope.get("transport_type") is None
        assert event.envelope["payload"]["error"]["code"] == "invalid_parameters"
        assert not repository.command_ready(command.job_id, command.message_id)
        repository.mark_event_sent(event.job_id, event.message_id)
        assert repository.command_ready(command.job_id, command.message_id)
        repository.accept_start(command)
        replay, = repository.pending_events()
        assert replay.message_id == event.message_id
        assert not repository.command_ready(command.job_id, command.message_id)
        assert repository.accept_start(start(command.job_id)).reason == "job_already_rejected"

    def test_invalid_new_command_cannot_fail_accepted_job(self, repository):
        command = start()
        repository.accept_start(command)
        invalid = start(command.job_id, payload={})
        assert repository.accept_start(invalid).command_status == "rejected"
        assert repository.get_events(command.job_id) == []
        assert repository.command_ready(invalid.job_id, invalid.message_id)
        assert repository.start_branch(command.job_id, "road", command.message_id)

    def test_unsupported_transport_does_not_create_fake_branch(self, repository):
        command = start()
        command.payload["transports"] = ["sea"]
        assert repository.accept_start(command).reason == "unsupported_transport"
        assert repository.get_job(command.job_id)["branches"] == []
        assert repository.get_events(command.job_id)[0].envelope["payload"]["error"]["code"] == "unsupported_transport"

    def test_partial_completion_and_delivery_are_independent(self, repository):
        command = start()
        repository.accept_start(command)
        for mode in ("road", "rail"):
            assert repository.start_branch(command.job_id, mode, command.message_id)
        road = repository.complete_branch(result(command, "road"), command.message_id)
        repository.mark_event_sent(road.job_id, road.message_id)
        assert not repository.command_ready(command.job_id, command.message_id)
        rail = repository.complete_branch(result(command, "rail"), command.message_id)
        assert not repository.command_ready(command.job_id, command.message_id)
        repository.mark_event_sent(rail.job_id, rail.message_id)
        assert repository.command_ready(command.job_id, command.message_id)
        assert {e.event_key for e in repository.response_events(command.job_id, command.message_id)} == {"terminal:road", "terminal:rail"}
        assert all(e.delivery_status == "superseded" for e in repository.get_events(command.job_id) if e.event_key.startswith("running:"))
        repository.accept_start(command)
        assert {e.message_id for e in repository.pending_events()} == {road.message_id, rail.message_id}
        assert not repository.command_ready(command.job_id, command.message_id)

    def test_first_terminal_event_is_immutable(self, repository):
        command = start()
        repository.accept_start(command)
        repository.start_branch(command.job_id, "road", command.message_id)
        first = repository.complete_branch(result(command, "road"), command.message_id)
        second = repository.complete_branch(result(command, "road", failed=True), command.message_id)
        assert second.message_id == first.message_id
        assert second.envelope == first.envelope
        assert not repository.start_branch(command.job_id, "road", command.message_id)
        second.envelope["payload"]["status"] = "tampered"
        assert repository.response_events(command.job_id, command.message_id)[0].envelope["payload"]["status"] == "completed"
        job = repository.get_job(command.job_id)
        job["request_payload"]["transports"].clear()
        assert repository.get_job(command.job_id)["request_payload"]["transports"] == ["rail", "road"]

    def test_failed_result_is_retained_without_automatic_recompute(self, repository):
        command = start()
        repository.accept_start(command)
        repository.start_branch(command.job_id, "road", command.message_id)
        repository.complete_branch(result(command, "road", failed=True), command.message_id)
        assert not repository.start_branch(command.job_id, "road", command.message_id)
        branch = next(b for b in repository.get_job(command.job_id)["branches"] if b["transport_type"] == "road")
        assert branch["status"] == "failed" and branch["error_code"] == "graph_build_failed"

    def test_completion_requires_running_and_accepted_source(self, repository):
        command = start()
        repository.accept_start(command)
        with pytest.raises(ValueError):
            repository.complete_branch(result(command, "road"), command.message_id)
        with pytest.raises(ValueError):
            repository.start_branch(command.job_id, "road", str(uuid.uuid4()))
        assert repository.get_events(command.job_id) == []

    def test_result_and_branch_are_rolled_back_together(self, repository):
        command = start()
        repository.accept_start(command)
        for mode in ("road", "rail"):
            repository.start_branch(command.job_id, mode, command.message_id)
        first = repository.complete_branch(result(command, "road"), command.message_id)
        # A colliding event ID forces persistence to fail after the branch UPDATE.
        with pytest.raises((ValueError, UniqueViolation)):
            repository.complete_branch(result(command, "rail", message_id=first.message_id), command.message_id)
        branch = next(b for b in repository.get_job(command.job_id)["branches"] if b["transport_type"] == "rail")
        assert branch["status"] == "running" and branch["finished_at"] is None
        assert [e.event_key for e in repository.response_events(command.job_id, command.message_id)] == ["terminal:road"]
        rail = repository.complete_branch(result(command, "rail"), command.message_id)
        assert rail.event_key == "terminal:rail"

    def test_early_cancel_does_not_require_start_or_branch(self, repository):
        command = start()
        stop = cancel(command)
        repository.accept_cancel(stop)
        assert repository.get_job(command.job_id)["request_payload"] is None
        assert repository.get_job(command.job_id)["branches"] == []
        event, = repository.get_events(command.job_id)
        assert event.event_key == "cancel" and "transport_type" not in event.envelope
        assert repository.accept_start(command).disposition == "canceled"
        assert repository.get_job(command.job_id)["branches"] == []
        assert not repository.command_ready(command.job_id, command.message_id)
        repository.mark_event_sent(event.job_id, event.message_id)
        assert repository.command_ready(command.job_id, command.message_id)
        repository.accept_cancel(stop)
        replay, = repository.pending_events()
        assert replay.message_id == event.message_id

    def test_cancel_supersedes_pending_results_and_blocks_late_completion(self, repository):
        command = start()
        repository.accept_start(command)
        for mode in ("road", "rail"):
            repository.start_branch(command.job_id, mode, command.message_id)
        road = repository.complete_branch(result(command, "road"), command.message_id)
        repository.accept_cancel(cancel(command))
        event, = repository.pending_events()
        assert event.event_key == "cancel"
        assert not repository.mark_event_sent(road.job_id, road.message_id)
        assert repository.complete_branch(result(command, "rail"), command.message_id) is None
        branches = {b["transport_type"]: b["status"] for b in repository.get_job(command.job_id)["branches"]}
        assert branches == {"road": "completed", "rail": "canceled"}
        repository.mark_event_sent(event.job_id, event.message_id)
        assert repository.command_ready(command.job_id, command.message_id)
        repository.accept_start(command)
        assert {e.event_key for e in repository.pending_events()} == {"cancel"}

    def test_error_recording_and_pending_order(self, repository):
        command = start()
        repository.accept_start(command)
        for mode in ("road", "rail"):
            repository.start_branch(command.job_id, mode, command.message_id)
        events = repository.pending_events()
        assert [e.sequence_no for e in events] == sorted(e.sequence_no for e in events)
        assert repository.pending_events(1) == events[:1]
        assert repository.pending_events(after_sequence=events[0].sequence_no) == events[1:]
        event = events[0]
        assert repository.record_send_error(event.job_id, event.message_id, "temporary broker failure")
        assert repository.pending_events()[0].message_id == event.message_id
        assert repository.mark_event_sent(event.job_id, event.message_id)
        assert not repository.record_send_error(event.job_id, event.message_id, "late error")
        with pytest.raises(ValueError):
            repository.pending_events(0)

    def test_nonfinite_json_and_invalid_identifiers_do_not_create_rows(self, repository):
        invalid = start()
        invalid.job_id = "not-a-uuid"
        with pytest.raises(ValueError):
            repository.accept_start(invalid)
        command = start()
        command.payload["facilities"] = [{"value": float("nan")}]
        with pytest.raises(ValueError):
            repository.accept_start(command)
        assert repository.get_job(command.job_id) is None


class OsmCacheContract:
    query = '[out:json];way["railway"](1,2,3,4);out geom;'

    def test_roundtrip_detaches_caller_objects(self, cache):
        payload = {"elements": [{"id": 1}]}
        key = cache.put(self.query, "rail_ways", {}, payload, 60)
        assert len(key) == 64
        payload["elements"].clear()
        response = cache.get(self.query, "rail_ways")
        assert response == {"elements": [{"id": 1}]}
        response["elements"].clear()
        assert cache.get(self.query, "rail_ways")["elements"] == [{"id": 1}]

    def test_query_type_version_and_exact_query_are_distinct(self, cache):
        cache.put(self.query, "rail_ways", {}, {"elements": []}, 60)
        assert cache.get(self.query, "rail_objects") is None
        assert cache.get(self.query, "rail_ways", format_version=2) is None
        assert cache.get(self.query + " ", "rail_ways") is None

    def test_expired_data_is_not_returned(self, cache, expire_cache):
        cache.put(self.query, "rail_ways", {}, {"elements": []}, 60)
        expire_cache()
        assert cache.get(self.query, "rail_ways") is None
        cache.put(self.query, "rail_ways", {}, {"elements": [{"id": 2}]}, 60)
        assert cache.get(self.query, "rail_ways") == {"elements": [{"id": 2}]}

    @pytest.mark.parametrize("payload", [{}, {"elements": {}}, {"elements": [], "remark": "runtime error"}, {"elements": [], "error": "failed"}])
    def test_invalid_response_cannot_replace_good_cache(self, cache, payload):
        cache.put(self.query, "rail_ways", {}, {"elements": []}, 60)
        with pytest.raises(ValueError):
            cache.put(self.query, "rail_ways", {}, payload, 60)
        assert cache.get(self.query, "rail_ways") == {"elements": []}

    def test_query_is_data_not_sql(self, cache):
        query = "'; DROP SCHEMA worker CASCADE; --"
        cache.put(query, "rail_objects", {}, {"elements": []}, 60)
        assert cache.get(query, "rail_objects") == {"elements": []}

    @pytest.mark.parametrize("ttl", [0, -1, True, 0.5])
    def test_invalid_ttl(self, cache, ttl):
        with pytest.raises(ValueError):
            cache.put(self.query, "rail_ways", {}, {"elements": []}, ttl)
