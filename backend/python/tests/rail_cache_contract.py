"""Rail input-cache behavior, shared by memory test doubles and PostgreSQL."""

import copy
import json
from unittest.mock import patch

import pytest

from graph_service.algorithms.rail_network_service import RailNetworkService
from graph_service.application.build_graph import TerritoryAnalysisService
from graph_service.config import config
from graph_service.db.errors import OsmCacheStorageError
from graph_service.domain.errors import OSMUnavailableError, OfflineDataNotFoundError
from graph_service.domain.models import AnalysisRequest, AnalysisStatus, TerritoryBounds

BBOX = TerritoryBounds(min_lat=1.0, min_lon=2.0, max_lat=3.0, max_lon=4.0)
WAYS = {"elements": [{
    "type": "way", "id": 101, "nodes": [1, 2], "tags": {"railway": "rail"},
    "geometry": [{"lat": 1.1, "lon": 2.1}, {"lat": 2.9, "lon": 3.9}],
}]}
OBJECTS = {"elements": [{
    "type": "node", "id": 1, "lat": 1.1, "lon": 2.1,
    "tags": {"railway": "station", "name": "Test station"},
}]}


def overpass_response(query):
    return copy.deepcopy(WAYS if 'way["railway"]' in query else OBJECTS)


def write_legacy_files(directory, broken=False):
    for suffix, payload in (("ways", WAYS), ("objects", OBJECTS)):
        path = directory / f"{BBOX.cache_key()}_rail_{suffix}.json"
        path.write_text("BROKEN LEGACY FILE" if broken else json.dumps({"response": payload}), encoding="utf-8")


class RailCacheContract:
    @pytest.fixture(autouse=True)
    def online_mode(self, monkeypatch):
        monkeypatch.setattr(config, "osm_offline_mode", False)

    def test_exact_repeat_reads_cache_without_overpass_or_legacy_files(self, cache, tmp_path):
        write_legacy_files(tmp_path, broken=True)
        loader = RailNetworkService(str(tmp_path), osm_cache=cache)
        with patch("graph_service.algorithms.rail_network_service.find_rail_fixture_files", side_effect=AssertionError("Unexpected fixture lookup")), \
             patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
            first = loader.fetch_data_from_bbox(BBOX)
            assert network.call_count == 2
            second = RailNetworkService(str(tmp_path), osm_cache=cache).fetch_data_from_bbox(BBOX)
            assert second == first
            assert network.call_count == 2
        assert first[1][1]["railway"] == "station"

    def test_expired_cache_refreshes_both_inputs(self, cache, expire_cache, tmp_path):
        loader = RailNetworkService(str(tmp_path), osm_cache=cache)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
            loader.fetch_data_from_bbox(BBOX)
            expire_cache()
            loader.fetch_data_from_bbox(BBOX)
            assert network.call_count == 4

    def test_refetch_bypasses_fresh_cache(self, cache, tmp_path):
        loader = RailNetworkService(str(tmp_path), osm_cache=cache)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
            loader.fetch_data_from_bbox(BBOX)
            loader.fetch_data_from_bbox(BBOX, refetch=True)
            assert network.call_count == 4

    def test_failed_refresh_does_not_replace_good_cache(self, cache, tmp_path):
        loader = RailNetworkService(str(tmp_path), osm_cache=cache)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response):
            first = loader.fetch_data_from_bbox(BBOX)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=OSMUnavailableError("Unavailable")):
            with pytest.raises(OSMUnavailableError):
                loader.fetch_data_from_bbox(BBOX, refetch=True)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=AssertionError("Unexpected network")):
            assert loader.fetch_data_from_bbox(BBOX) == first

    def test_expired_data_is_not_served_when_overpass_fails(self, cache, expire_cache, tmp_path):
        loader = RailNetworkService(str(tmp_path), osm_cache=cache)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response):
            loader.fetch_data_from_bbox(BBOX)
        expire_cache()
        write_legacy_files(tmp_path)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=OSMUnavailableError("Unavailable")):
            with pytest.raises(OSMUnavailableError):
                loader.fetch_data_from_bbox(BBOX)

    def test_successful_first_query_is_reused_after_second_query_failed(self, cache, tmp_path):
        calls = []
        fail_objects = True

        def network(query):
            calls.append("ways" if 'way["railway"]' in query else "objects")
            if calls[-1] == "objects" and fail_objects:
                raise OSMUnavailableError("Objects query failed")
            return overpass_response(query)

        loader = RailNetworkService(str(tmp_path), osm_cache=cache)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=network):
            with pytest.raises(OSMUnavailableError):
                loader.fetch_data_from_bbox(BBOX)
            assert calls == ["ways", "objects"]
            calls.clear()
            fail_objects = False
            loader.fetch_data_from_bbox(BBOX)
            assert calls == ["objects"]

    @pytest.mark.parametrize("bad", [None, [], {"elements": {}}, {"elements": ["bad"]},
                                     {"elements": [{"type": "node", "tags": {}}]},
                                     {"elements": [], "remark": "runtime error"}, {"elements": [], "value": float("nan")}])
    def test_bad_reply_is_not_cached(self, cache, tmp_path, bad):
        loader = RailNetworkService(str(tmp_path), osm_cache=cache)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", return_value=bad) as network:
            with pytest.raises(OSMUnavailableError):
                loader.fetch_data_from_bbox(BBOX)
        query = network.call_args[0][0]
        assert cache.get(query, "rail_ways") is None

    def test_damaged_cached_reply_is_refreshed(self, cache, tmp_path):
        class DamagedRead:
            def get(self, query, kind):
                return {"elements": [], "remark": "corrupted"}
            def put(self, *args):
                return cache.put(*args)

        loader = RailNetworkService(str(tmp_path), osm_cache=DamagedRead())
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
            loader.fetch_data_from_bbox(BBOX)
            assert network.call_count == 2
        ways_query = network.call_args_list[0][0][0]
        assert cache.get(ways_query, "rail_ways") == WAYS

    def test_one_snapshot_per_full_analysis_including_refetch(self, cache, tmp_path):
        service = TerritoryAnalysisService(str(tmp_path), osm_cache=cache)
        request = AnalysisRequest(bbox=BBOX, transport_mode="rail", output_dir=str(tmp_path),
                                  save_artifacts=False, include_geojson_payload=False, refetch=True)
        with patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
            response = service.run_analysis(request)
            assert response.status == AnalysisStatus.SUCCESS.value, response.error_message
            assert network.call_count == 2
            request.refetch = False
            repeated = service.run_analysis(request)
            assert repeated.status == AnalysisStatus.SUCCESS.value, repeated.error_message
            assert network.call_count == 2

    def test_offline_mode_ignores_cache_even_with_refetch(self, cache, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "osm_offline_mode", True)
        write_legacy_files(tmp_path)
        loader = RailNetworkService(str(tmp_path), osm_cache=cache)
        with patch.object(cache, "get", side_effect=AssertionError("Unexpected DB read")), \
             patch.object(cache, "put", side_effect=AssertionError("Unexpected DB write")), \
             patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=AssertionError("Unexpected network")):
            ways, tags, _ = loader.fetch_data_from_bbox(BBOX, refetch=True)
            assert ways == WAYS and tags[1]["name"] == "Test station"

    def test_missing_offline_fixture_does_not_try_cache_or_network(self, cache, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "osm_offline_mode", True)
        loader = RailNetworkService(str(tmp_path), osm_cache=cache)
        with patch.object(cache, "get", side_effect=AssertionError("Unexpected DB")), \
             patch("graph_service.algorithms.rail_network_service.find_rail_fixture_files", return_value=(None, None)), \
             patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=AssertionError("Unexpected network")):
            with pytest.raises(OfflineDataNotFoundError):
                loader.fetch_data_from_bbox(BBOX)

    @pytest.mark.parametrize("failure", ["get", "put"])
    def test_cache_error_is_not_bypassed_or_converted_to_analysis_error(self, cache, tmp_path, failure):
        service = TerritoryAnalysisService(str(tmp_path), osm_cache=cache)
        request = AnalysisRequest(bbox=BBOX, transport_mode="rail", output_dir=str(tmp_path), save_artifacts=False)
        with patch.object(cache, failure, side_effect=OSError("Database unavailable")), \
             patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
            with pytest.raises(OsmCacheStorageError):
                service.run_analysis(request)
            assert network.call_count == (0 if failure == "get" else 1)
