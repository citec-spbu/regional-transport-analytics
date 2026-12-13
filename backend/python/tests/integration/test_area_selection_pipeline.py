import json
from unittest.mock import patch

import geopandas as gpd
import networkx as nx
import osmnx as ox
import pytest
from shapely.geometry import Point, box

from graph_service.application import TerritoryAnalysisService, GraphSerializer
from graph_service.application.metrics_service import GraphMetricsService
from graph_service.config import config, FacilitySelectionSettings
from graph_service.domain.models import AnalysisRequest, TerritoryBounds
from graph_service.kafka.analysis import calculate_result
from graph_service.kafka.schemas import StartCommandPayload
from graph_service.application.cancellation import CancellationToken


def prepare(tmp_path, span, only_small=False):
    bounds = TerritoryBounds(59, 30, 59 + span, 30 + span)
    road = nx.MultiDiGraph(crs="EPSG:4326")
    for i in range(1, 5):
        road.add_node(i, x=30.005, y=59 + .002 * i)
        if i > 1:
            road.add_edge(i - 1, i, length=222.0)
            road.add_edge(i, i - 1, length=222.0)
    ox.save_graphml(road, tmp_path / f"{bounds.cache_key()}_roads.graphml")
    centers = gpd.GeoSeries([Point(30.005, 59 + .002 * i) for i in range(1, 5)], crs=4326).to_crs(6933)
    def footprint(index, width, height):
        center = centers.iloc[index]
        return box(center.x - width / 2, center.y - height / 2, center.x + width / 2, center.y + height / 2)
    shapes = [footprint(0, 10, 10)]
    if not only_small:
        shapes += [footprint(1, 200, 100), footprint(2, 200, 200), centers.iloc[3]]
    features = gpd.GeoDataFrame({"building": ["warehouse"] * len(shapes)}, geometry=shapes, crs=6933).to_crs(4326)
    features.to_file(tmp_path / f"{bounds.cache_key()}_facilities.geojson", driver="GeoJSON")
    return AnalysisRequest(
        bbox=bounds, facility_source="osm", output_dir=str(tmp_path),
        save_artifacts=False, include_geojson_payload=False,
    )


@pytest.mark.parametrize("span,level,count", [(.01, "detailed", 4), (.2, "regional", 3), (1, "coarse", 2)])
def test_pipeline_filters_objects_but_preserves_roads_and_metric_consistency(tmp_path, span, level, count):
    request = prepare(tmp_path, span)
    with patch.object(config, "osm_offline_mode", True), patch.object(config, "fixtures_dir", str(tmp_path)):
        response = TerritoryAnalysisService().run_analysis(request)
    assert response.status == "success", response.error_message
    summary = response.summary["facility_selection"]
    assert summary["level"] == level
    assert summary["osm_candidate_count"] == 4
    assert summary["osm_selected_count"] == count
    assert summary["osm_unknown_area_count"] == 1
    payload = GraphSerializer.serialize(response.graph_object).to_dict()
    assert sum(n["attributes"]["object_type"] == "warehouse" for n in payload["nodes"]) == count
    assert any(e["attributes"]["edge_type"] == "road" for e in payload["edges"])
    metrics = {m.name: m.value for m in GraphMetricsService.calculate_metrics(response.graph_object) if m.node_id is None}
    assert metrics["warehouse_count"] == count
    assert metrics["selection_osm_selected_count"] == count


def test_user_facility_is_preserved_in_hybrid_analysis(tmp_path):
    request = prepare(tmp_path, 1)
    request.facility_source = "hybrid"
    request.osm_facilities_limit = 1
    request.facilities = [{"id": "user", "name": "User warehouse", "lat": 59.004, "lon": 30.005, "type": "warehouse"}]
    with patch.object(config, "osm_offline_mode", True), patch.object(config, "fixtures_dir", str(tmp_path)):
        response = TerritoryAnalysisService().run_analysis(request)
    assert response.status == "success", response.error_message
    assert "user" in response.graph_object.nodes
    summary = response.summary["facility_selection"]
    assert summary["user_preserved_count"] == 1
    assert summary["osm_selected_count"] == 1
    assert summary["osm_excluded_by_limit_count"] == 1
    assert summary["osm_excluded_by_area_count"] == 2


def test_empty_selection_is_successful_kafka_result_with_zero_warehouses(tmp_path):
    request = prepare(tmp_path, 1, only_small=True)
    payload = StartCommandPayload.from_dict({"area": {
        "first_point": {"latitude": 59, "longitude": 30},
        "second_point": {"latitude": 60, "longitude": 31},
    }, "transports": ["road"]})
    with patch.object(config, "osm_offline_mode", True), patch.object(config, "fixtures_dir", str(tmp_path)), patch.object(config, "data_dir", str(tmp_path)):
        result = calculate_result(TerritoryAnalysisService(), "test-job", "road", payload, CancellationToken())
    result = json.loads(json.dumps(result.to_dict(), allow_nan=False))
    assert result["payload"]["status"] == "completed", result
    assert result["payload"]["graph"] == {"nodes": [], "edges": []}
    metrics = {m["name"]: m["value"] for m in result["payload"]["metrics"]}
    assert metrics["warehouse_count"] == 0
    assert metrics["selection_osm_excluded_by_area_count"] == 1


def test_rail_stations_are_preserved_even_with_coarse_warehouse_policy(tmp_path):
    request = AnalysisRequest(
        bbox=TerritoryBounds(59.795, 30.385, 59.824, 30.441), transport_mode="rail",
        output_dir=str(tmp_path), save_artifacts=False,
    )
    settings = FacilitySelectionSettings(detailed_max_area_km2=.1, regional_max_area_km2=1)
    with patch.object(config, "osm_offline_mode", True), patch.object(config, "facility_selection", settings):
        response = TerritoryAnalysisService().run_analysis(request)
    assert response.status == "success", response.error_message
    assert {f.name for f in response.facilities} == {"Шушары", "Юный"}
    assert all(f.cargo_status == "unknown" for f in response.facilities)
