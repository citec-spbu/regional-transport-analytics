"""One BBox across an administrative seam; Go owns selected region UUIDs.

These are real Python pipelines with offline data and MockKafkaTransport, not
an end-to-end check of the Go HTTP API or its region containment validation.
"""

import asyncio
import json
from collections import Counter
from unittest.mock import patch

import geopandas as gpd
import networkx as nx
import osmnx as ox
import pandas as pd
import pytest
from shapely.geometry import Point

from graph_service.algorithms.facility_service import FacilityService
from graph_service.config import config
from graph_service.domain.models import TerritoryBounds
from graph_service.kafka import AnalysisWorker, MockKafkaTransport
from graph_service.kafka.analysis import calculate_result
from graph_service.kafka.schemas import StartCommandPayload
from graph_service.application import TerritoryAnalysisService
from graph_service.application.cancellation import CancellationToken
from tests.identifiers import uuid_for
from tests.worker_recovery_support import close_worker
from tests.worker_storage_support import wait_until


def prepare_bbox(tmp_path):
    # The administrative seam is longitude 30.02. Neither pipeline receives
    # that line: infrastructure on both sides belongs to one calculation.
    bounds = TerritoryBounds(59, 30, 59.04, 30.04)
    coordinates = [(30.002, 59.02), (30.02, 59.02), (30.038, 59.02)]
    road = nx.MultiDiGraph(crs="EPSG:4326")
    for i, (lon, lat) in enumerate(coordinates, 1):
        road.add_node(i, x=lon, y=lat)
        if i > 1:
            road.add_edge(i - 1, i, length=1030.0)
            road.add_edge(i, i - 1, length=1030.0)
    ox.save_graphml(road, tmp_path / f"{bounds.cache_key()}_roads.graphml")
    gpd.GeoDataFrame(
        {"building": ["warehouse"] * 3, "name": ["West", "Seam", "East"]},
        geometry=[Point(*coordinate) for coordinate in coordinates], crs=4326,
    ).to_file(tmp_path / f"{bounds.cache_key()}_facilities.geojson", driver="GeoJSON")
    rail_way = {
        "type": "way", "id": 500, "tags": {"railway": "rail"}, "nodes": [201, 202, 203],
        "geometry": [{"lon": lon, "lat": lat} for lon, lat in coordinates],
    }
    objects = [
        {"type": "node", "id": 201, "lon": coordinates[0][0], "lat": coordinates[0][1],
         "tags": {"railway": "station", "name": "West station"}},
        {"type": "node", "id": 202, "lon": coordinates[1][0], "lat": coordinates[1][1],
         "tags": {"railway": "switch"}},
        {"type": "node", "id": 203, "lon": coordinates[2][0], "lat": coordinates[2][1],
         "tags": {"railway": "station", "name": "East station"}},
    ]
    for suffix, elements in (("rail_ways", [rail_way]), ("rail_objects", objects)):
        (tmp_path / f"{bounds.cache_key()}_{suffix}.json").write_text(json.dumps({"elements": elements}))
    return bounds


@pytest.mark.parametrize("transports,reverse_corners", [
    (["road"], False), (["rail"], False), (["road", "rail"], False), (["road", "rail"], True),
])
def test_one_job_keeps_transport_connections_across_region_seam(tmp_path, transports, reverse_corners):
    bounds = prepare_bbox(tmp_path)
    points = [{"latitude": bounds.min_lat, "longitude": bounds.min_lon},
              {"latitude": bounds.max_lat, "longitude": bounds.max_lon}]
    if reverse_corners:
        points.reverse()
    job_id = uuid_for("cross-region-bbox")
    command = {
        "message_id": uuid_for("cross-region-start"), "job_id": job_id, "type": "START",
        "payload": {"area": {"first_point": points[0], "second_point": points[1]}, "transports": transports},
    }

    async def run():
        transport = MockKafkaTransport()
        worker = AnalysisWorker(transport, outbox_interval=.01)
        task = asyncio.create_task(worker.start())
        try:
            await transport.put_test_command("analysis.commands", job_id, command)
            await wait_until(lambda: bool(transport.get_committed_messages()), task)
            results = [(key, message) for key, message in transport.get_sent_messages("analysis.results")
                       if message["type"] == "RESULT"]
            assert Counter(message["transport_type"] for _, message in results) == Counter(transports)
            assert all(key == job_id and message["job_id"] == job_id for key, message in results)
            return [message for _, message in results]
        finally:
            await close_worker(worker, task)

    with patch.object(config, "osm_offline_mode", True), patch.object(config, "fixtures_dir", str(tmp_path)), patch.object(config, "data_dir", str(tmp_path)):
        results = asyncio.run(run())
    for result in results:
        assert result["payload"]["status"] == "completed", result
        payload = result["payload"]["graph"]
        assert len({node["id"] for node in payload["nodes"]}) == len(payload["nodes"])
        assert len({edge["id"] for edge in payload["edges"]}) == len(payload["edges"])
        graph = nx.DiGraph((edge["source"], edge["target"]) for edge in payload["edges"])
        if result["transport_type"] == "road":
            warehouses = {node["attributes"]["name"]: node["id"] for node in payload["nodes"]
                          if node["attributes"]["object_type"] == "warehouse"}
            assert set(warehouses) == {"West", "Seam", "East"}
            assert nx.has_path(graph, warehouses["West"], warehouses["East"])
            assert nx.has_path(graph, warehouses["East"], warehouses["West"])
            roads = nx.DiGraph((edge["source"], edge["target"]) for edge in payload["edges"]
                               if edge["attributes"]["edge_type"] == "road")
            assert nx.has_path(roads, "1", "3")
            assert nx.has_path(roads, "3", "1")
            metrics = {m["name"]: m["value"] for m in result["payload"]["metrics"] if "node_id" not in m}
            assert metrics["warehouse_count"] == 3
            assert metrics["selection_osm_candidate_count"] == 3
            assert metrics["selection_area_km2"] < 100  # the whole BBox, not two summed regions
        else:
            assert nx.has_path(graph, "osm_node:201", "osm_node:203")
            assert nx.has_path(graph, "osm_node:203", "osm_node:201")


def test_duplicate_osm_object_at_region_seam_is_selected_once():
    features = gpd.GeoDataFrame(
        {"building": ["warehouse"] * 4},
        geometry=[Point(30.002, 59.02), Point(30.02, 59.02), Point(30.02, 59.02), Point(30.038, 59.02)],
        crs=4326, index=pd.MultiIndex.from_tuples([("node", 1), ("node", 2), ("node", 2), ("node", 3)]),
    )
    selected, audit = FacilityService.select_warehouses_from_gdf(features)
    assert len(selected) == len(audit) == 3
    assert sum("osm:node/2" in row["source_osm_ids"] for row in selected) == 1


def test_missing_rail_infrastructure_is_not_replaced_by_cross_region_connection(tmp_path):
    bounds = prepare_bbox(tmp_path)
    ways = []
    for way_id, nodes, longitudes in ((501, [201, 202], [30.002, 30.018]),
                                     (502, [203, 204], [30.022, 30.038])):
        ways.append({"type": "way", "id": way_id, "tags": {"railway": "rail"}, "nodes": nodes,
                     "geometry": [{"lon": lon, "lat": 59.02} for lon in longitudes]})
    (tmp_path / f"{bounds.cache_key()}_rail_ways.json").write_text(json.dumps({"elements": ways}))
    (tmp_path / f"{bounds.cache_key()}_rail_objects.json").write_text(json.dumps({"elements": []}))
    payload = StartCommandPayload.from_dict({"area": {
        "first_point": {"latitude": 59, "longitude": 30},
        "second_point": {"latitude": bounds.max_lat, "longitude": bounds.max_lon},
    }, "transports": ["rail"]})
    with patch.object(config, "osm_offline_mode", True), patch.object(config, "fixtures_dir", str(tmp_path)), patch.object(config, "data_dir", str(tmp_path)):
        result = calculate_result(TerritoryAnalysisService(), uuid_for("disconnected-regions"), "rail", payload, CancellationToken())
    assert result.payload["status"] == "completed", result.payload
    graph = nx.DiGraph((edge["source"], edge["target"]) for edge in result.payload["graph"]["edges"])
    assert not nx.has_path(graph, "osm_node:201", "osm_node:204")
    assert nx.number_weakly_connected_components(graph) == 2
