import json
import socket
from unittest.mock import patch

import geopandas as gpd
import pytest

from graph_service.benchmark import fetch_rail_area, load_snapshot, measure, prepare, run, save_features, sha256, write_json
from graph_service.algorithms.logistics_graph_service import LogisticsGraphService
from tests.integration.test_cross_region_bbox import prepare_bbox


def snapshot(tmp_path):
    bounds = prepare_bbox(tmp_path)
    features_file = tmp_path / f"{bounds.cache_key()}_facilities.geojson"
    features = gpd.read_file(features_file)
    features.index = ["osm:node/101", "osm:node/102", "osm:node/103"]
    save_features(tmp_path / "features.geojson", features)
    files = {
        "road_graph": f"{bounds.cache_key()}_roads.graphml", "road_features": "features.geojson",
        "rail_ways": f"{bounds.cache_key()}_rail_ways.json", "rail_objects": f"{bounds.cache_key()}_rail_objects.json",
    }
    manifest = {"schema_version": 1, "name": "two-region-fixture", "region_names": ["West", "East"],
                "bounds": bounds.to_dict(), "modes": ["road", "rail"], "files": files,
                "sha256": {key: sha256(tmp_path / filename) for key, filename in files.items()}}
    path = tmp_path / "manifest.json"
    write_json(path, manifest)
    return path


def test_real_pipelines_repeat_on_same_frozen_inputs_and_write_results(tmp_path):
    manifest = snapshot(tmp_path)
    rows = run([manifest], tmp_path / "results", repeats=3, warmups=1, limit=100, knn=None, snap_distance=250.0)
    assert len(rows) == 6
    assert {row["transport"] for row in rows} == {"road", "rail"}
    assert all(row["network_attempts"] == 0 for row in rows)
    for mode in ("road", "rail"):
        group = [row for row in rows if row["transport"] == mode]
        assert len({row["result_sha256"] for row in group}) == 1
        assert all(row["total_compute_s"] > 0 and row["metrics_s"] > 0 for row in group)
    assert all(row["objects_after"] == 3 for row in rows if row["transport"] == "road")
    assert all(row["objects_after"] == 2 for row in rows if row["transport"] == "rail")
    assert (tmp_path / "results/summary.csv").is_file()
    assert (tmp_path / "results/runs.csv").is_file()
    metadata = json.loads((tmp_path / "results/metadata.json").read_text())
    assert metadata["environment"]["python_source_sha256"]
    assert metadata["snapshots"][0]["manifest_sha256"] == sha256(manifest)


def test_checksum_mismatch_rejected_before_computation(tmp_path):
    manifest = snapshot(tmp_path)
    with (tmp_path / "features.geojson").open("a") as stream:
        stream.write(" ")
    with pytest.raises(ValueError, match="checksum"):
        load_snapshot(manifest)


def test_network_attempt_fails_measured_run(tmp_path):
    loaded = load_snapshot(snapshot(tmp_path))
    def unexpected_network(*args, **kwargs):
        return socket.create_connection(("127.0.0.1", 1))
    with patch.object(LogisticsGraphService, "calculate_all_routes", unexpected_network):
        with pytest.raises(RuntimeError, match="forbidden"):
            measure(loaded, "road", tmp_path / "scratch")


def test_requires_three_repeats_and_preserves_existing_results(tmp_path):
    manifest = snapshot(tmp_path)
    with pytest.raises(ValueError, match="three"):
        run([manifest], tmp_path / "results", repeats=2)
    output = tmp_path / "results"
    output.mkdir()
    (output / "runs.csv").write_text("existing")
    with pytest.raises(ValueError, match="already exist"):
        run([manifest], output)
    assert (output / "runs.csv").read_text() == "existing"


def test_preparation_resumes_after_failure_without_redownloading_completed_inputs(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    loaded = load_snapshot(snapshot(source))
    output = tmp_path / "prepared"
    with patch("graph_service.benchmark.RoadNetworkService.fetch_and_build_from_bbox", return_value=loaded["road_graph"]) as roads, \
         patch("graph_service.benchmark.execute_with_overpass_fallback", return_value=loaded["road_features"]) as features, \
         patch("graph_service.benchmark.fetch_rail_json", side_effect=[RuntimeError("remote unavailable"), loaded["rail_ways"], loaded["rail_objects"]]):
        with pytest.raises(RuntimeError, match="unavailable"):
            prepare(output, "resumed", loaded["bounds"], ["West", "East"])
        prepare(output, "resumed", loaded["bounds"], ["West", "East"])
        assert roads.call_count == features.call_count == 1
    prepared = load_snapshot(output / "manifest.json")
    assert prepared["road_graph"].number_of_nodes() == loaded["road_graph"].number_of_nodes()
    assert prepared["road_features"].index.tolist() == loaded["road_features"].index.tolist()
    with pytest.raises(ValueError, match="complete"):
        prepare(output, "resumed", loaded["bounds"], ["West", "East"])


def test_tiled_rail_snapshot_deduplicates_ids_and_resumes_from_saved_tiles(tmp_path):
    from graph_service.domain.models import TerritoryBounds
    bounds = TerritoryBounds(59, 30, 59.04, 30.04)
    with patch("graph_service.benchmark.fetch_rail_json", return_value={"elements": [
        {"type": "node", "id": 1, "version": 2}, {"type": "way", "id": 1, "version": 1},
    ]}) as fetch:
        first = fetch_rail_area(bounds, "rail_ways", tmp_path, max_area_km2=3)
        assert fetch.call_count > 1
        count = fetch.call_count
        second = fetch_rail_area(bounds, "rail_ways", tmp_path, max_area_km2=3)
        assert fetch.call_count == count
    assert first == second
    assert len(first["elements"]) == 2  # equal numeric IDs of different OSM types remain distinct
