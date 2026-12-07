from datetime import datetime, timedelta, timezone
import io
import json
from unittest.mock import patch

import pytest

from graph_service.config import config
from graph_service.db.osm_cache import MemoryOsmCacheRepository
from graph_service.algorithms.rail_network_service import RailNetworkService
from graph_service.http.osm_client import query_overpass_json
from tests.rail_cache_contract import RailCacheContract, BBOX, WAYS, overpass_response, write_legacy_files


class TestRailMemoryCache(RailCacheContract):
    @pytest.fixture
    def clock(self):
        return [datetime.now(timezone.utc)]

    @pytest.fixture
    def cache(self, clock):
        return MemoryOsmCacheRepository(clock=lambda: clock[0])

    @pytest.fixture
    def expire_cache(self, clock):
        def expire():
            clock[0] += timedelta(days=8)
        return expire


def test_legacy_file_mode_still_works_and_refetches(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "osm_offline_mode", False)
    write_legacy_files(tmp_path)
    loader = RailNetworkService(str(tmp_path))
    with patch("graph_service.algorithms.rail_network_service.find_rail_fixture_files", return_value=(None, None)), \
         patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
        assert loader.fetch_data_from_bbox(BBOX)[0] == WAYS
        network.assert_not_called()
        loader.fetch_data_from_bbox(BBOX, refetch=True)
        assert network.call_count == 2


def test_partial_overpass_error_moves_to_next_mirror(monkeypatch):
    monkeypatch.setattr(config.overpass, "mirrors", ["https://first.example/api", "https://second.example/api"])
    bad = io.BytesIO(json.dumps({"elements": [], "remark": "runtime timeout"}).encode())
    good = io.BytesIO(json.dumps({"elements": []}).encode())
    with patch("graph_service.http.osm_client.urllib.request.urlopen", side_effect=[bad, good]) as network, \
         patch("graph_service.http.osm_client.time.sleep"):
        assert query_overpass_json("query") == {"elements": []}
        assert network.call_count == 2
