"""Reproducible, sequential benchmarks of the real road/rail pipelines.

Preparation may access OSM. Measured runs use preloaded snapshots, reset mutable
inputs before the clock starts, and reject any attempted network connection.
"""

import argparse
import copy
import csv
import hashlib
import io
import inspect
import json
import math
import os
import platform
import socket
import statistics
import subprocess
import time
from contextlib import ExitStack, redirect_stdout
from dataclasses import asdict
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl

import geopandas as gpd
import osmnx as ox
import requests

from graph_service.algorithms.facility_service import FacilityService
from graph_service.algorithms.logistics_graph_service import LogisticsGraphService
from graph_service.algorithms.rail_facility_service import RailFacilityService
from graph_service.algorithms.rail_network_service import RailNetworkService
from graph_service.algorithms.road_network_service import RoadNetworkService
from graph_service.application import GraphSerializer, TerritoryAnalysisService
from graph_service.application.metrics_service import GraphMetricsService
from graph_service.application.rail_metrics_service import RailMetricsService
from graph_service.config import config
from graph_service.domain.facility_selection import WarehouseSelectionPolicy
from graph_service.domain.models import AnalysisRequest, TerritoryBounds
from graph_service.domain.osm import validate_overpass_response
from graph_service.http.osm_client import execute_with_overpass_fallback


STAGES = ("selection_s", "binding_s", "network_build_s", "routes_s", "graph_build_s", "legacy_graph_s", "metrics_s")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def save_features(path, features):
    columns = [key for key in FacilityService.TAGS_TO_KEEP if key in features.columns]
    document = json.loads(features[columns + [features.geometry.name]].to_json())
    for feature, idx in zip(document["features"], features.index):
        feature["id"] = FacilityService._format_osm_id(idx)
    write_json(path, document)


def fetch_rail_json(query):
    # Use the same requests transport as OSMnx, so the acquisition HTTP timer
    # includes both road and rail requests. Production HTTP code is unchanged.
    def download():
        response = requests.post(
            f"{ox.settings.overpass_url.rstrip('/')}/interpreter", data={"data": query},
            timeout=config.overpass.requests_timeout_sec,
        )
        response.raise_for_status()
        payload = response.json()
        validate_overpass_response(payload)
        return payload
    return execute_with_overpass_fallback(download)


def fetch_rail_area(bounds, kind, output, max_area_km2=100.0):
    area = WarehouseSelectionPolicy.from_bounds(bounds, config.facility_selection).area_km2
    divisions = max(1, math.ceil(math.sqrt(area / max_area_km2)))
    elements = {}
    timestamps = set()
    for y in range(divisions):
        for x in range(divisions):
            tile = TerritoryBounds(
                bounds.min_lat + (bounds.max_lat - bounds.min_lat) * y / divisions,
                bounds.min_lon + (bounds.max_lon - bounds.min_lon) * x / divisions,
                bounds.min_lat + (bounds.max_lat - bounds.min_lat) * (y + 1) / divisions,
                bounds.min_lon + (bounds.max_lon - bounds.min_lon) * (x + 1) / divisions,
            )
            cache = output / f"{kind}_{y}_{x}_of_{divisions}.json"
            if cache.exists():
                response = json.loads(cache.read_text())
                validate_overpass_response(response)
            else:
                print(f"Acquiring {kind} tile {y * divisions + x + 1}/{divisions ** 2}", flush=True)
                query = RailNetworkService._queries(tile)[0 if kind == "rail_ways" else 1]
                response = fetch_rail_json(query)
                write_json(cache, response)
            timestamp = response.get("osm3s", {}).get("timestamp_osm_base")
            if timestamp:
                timestamps.add(timestamp)
            for element in response["elements"]:
                key = (element["type"], element["id"])
                previous = elements.get(key)
                if previous is None or element.get("version", 0) > previous.get("version", 0):
                    elements[key] = element
    return {"elements": list(elements.values()), "source_osm_base_timestamps": sorted(timestamps),
            "preparation_tiles": divisions ** 2}


def prepare(output, name, bounds, region_names, modes=("road", "rail"), http_method="POST"):
    """Freeze source inputs; resume partial acquisition of the same case."""
    output = Path(output)
    bounds.validate()
    if http_method not in {"GET", "POST"}:
        raise ValueError("HTTP method must be GET or POST")
    if not name.strip() or not region_names or not set(modes) <= {"road", "rail"} or not modes:
        raise ValueError("Provide a case name, region names and road/rail modes")
    description = {"name": name, "bounds": bounds.to_dict(), "region_names": list(region_names), "modes": list(modes)}
    request_path = output / "prepare_request.json"
    if (output / "manifest.json").exists():
        raise ValueError("Snapshot already complete; use a new directory to refresh it")
    if output.exists() and any(output.iterdir()):
        if not request_path.exists() or json.loads(request_path.read_text()) != description:
            raise ValueError(f"Snapshot directory contains different inputs: {output}")
    output.mkdir(parents=True, exist_ok=True)
    write_json(request_path, description)
    timings = {"http_requests_s": 0.0, "http_request_count": 0}
    progress = output / "preparation_progress.json"
    if progress.exists():
        timings.update(json.loads(progress.read_text()))
    previous_total = timings.get("preparation_total_s", 0.0)
    send = requests.sessions.Session.send

    def timed_send(session, *args, **kwargs):
        request = args[0]
        if http_method == "GET" and request.method == "POST" and request.url.endswith("/interpreter"):
            request = copy.copy(request)
            request.headers = request.headers.copy()
            body = request.body.decode() if isinstance(request.body, bytes) else request.body
            request.prepare_url(request.url, parse_qsl(body or ""))
            request.method, request.body = "GET", None
            request.headers.pop("Content-Length", None)
            request.headers.pop("Content-Type", None)
            args = (request, *args[1:])
        started = time.perf_counter()
        timings["http_request_count"] += 1
        try:
            response = send(session, *args, **kwargs)
            if response.url.split("?")[0].endswith("/interpreter"):
                # OSMnx otherwise retries 429/504 recursively without a limit.
                response.raise_for_status()
                validate_overpass_response(response.json())
            return response
        finally:
            timings["http_requests_s"] += time.perf_counter() - started

    started = time.perf_counter()
    files = {}

    def checkpoint():
        timings["preparation_total_s"] = previous_total + time.perf_counter() - started
        write_json(progress, timings)

    try:
        with patch.object(requests.sessions.Session, "send", timed_send):
            if "road" in modes:
                files.update(road_graph="road.graphml", road_features="road_features.geojson")
                if not (output / files["road_graph"]).exists():
                    stage = time.perf_counter()
                    graph = RoadNetworkService(str(output)).fetch_and_build_from_bbox(bounds)
                    timings["road_acquisition_and_topology_s"] = time.perf_counter() - stage
                    ox.save_graphml(graph, output / files["road_graph"])
                    checkpoint()
                if not (output / files["road_features"]).exists():
                    stage = time.perf_counter()
                    features = execute_with_overpass_fallback(
                        ox.features_from_bbox, bbox=bounds.to_osmnx_bbox(), tags=FacilityService.WAREHOUSE_OSM_TAGS,
                    )
                    timings["road_features_acquisition_s"] = time.perf_counter() - stage
                    save_features(output / files["road_features"], features)
                    checkpoint()
            if "rail" in modes:
                for kind in ("rail_ways", "rail_objects"):
                    files[kind] = f"{kind}.json"
                    if not (output / files[kind]).exists():
                        stage = time.perf_counter()
                        response = fetch_rail_area(bounds, kind, output)
                        timings[f"{kind}_acquisition_s"] = time.perf_counter() - stage
                        write_json(output / files[kind], response)
                        checkpoint()
    finally:
        checkpoint()
    manifest = {
        "schema_version": 1, "name": name, "region_names": list(region_names),
        "bounds": bounds.to_dict(), "modes": list(modes), "source": "OpenStreetMap/Overpass",
        "prepared_at_utc": datetime.now(timezone.utc).isoformat(),
        "files": files, "sha256": {key: sha256(output / filename) for key, filename in files.items()},
        "preparation": timings,
        "acquisition_settings": {"mirrors": config.overpass.mirrors, "timeout_s": config.overpass.requests_timeout_sec,
                                 "osmnx_cache": ox.settings.use_cache, "slot_check": ox.settings.overpass_rate_limit,
                                 "http_method": http_method,
                                 "osmnx_max_query_area_m2": ox.settings.max_query_area_size,
                                 "rail_max_tile_area_km2": 100.0},
    }
    write_json(output / "manifest.json", manifest)
    return manifest


def load_snapshot(path):
    path = Path(path).resolve()
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported snapshot schema_version")
    bounds = TerritoryBounds(**manifest["bounds"])
    bounds.validate()
    loaded = {"manifest": manifest, "bounds": bounds, "path": str(path)}
    started = time.perf_counter()
    for key, filename in manifest["files"].items():
        file = path.parent / filename
        if sha256(file) != manifest["sha256"][key]:
            raise ValueError(f"Snapshot checksum mismatch: {file}")
        if key == "road_graph":
            loaded[key] = ox.load_graphml(file)
        elif key == "road_features":
            document = json.loads(file.read_text(encoding="utf-8"))
            loaded[key] = gpd.GeoDataFrame.from_features(document["features"], crs="EPSG:4326")
            loaded[key].index = [feature["id"] for feature in document["features"]]
        else:
            loaded[key] = json.loads(file.read_text(encoding="utf-8"))
    loaded["input_read_s"] = time.perf_counter() - started
    for mode in manifest["modes"]:
        required = ("road_graph", "road_features") if mode == "road" else ("rail_ways", "rail_objects")
        if mode not in {"road", "rail"} or any(key not in loaded for key in required):
            raise ValueError(f"Incomplete snapshot for {mode}")
    return loaded


def measure(snapshot, mode, scratch, *, limit=100, knn=None, snap_distance=250.0):
    """Measure production algorithms. Only input loaders are substituted."""
    bounds = snapshot["bounds"]
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    timings = {stage: 0.0 for stage in STAGES}
    reset_started = time.perf_counter()
    # Snapping mutates the graph; every repeat must start with the same topology.
    road = copy.deepcopy(snapshot.get("road_graph")) if mode == "road" else None
    features = snapshot.get("road_features").copy(deep=True) if mode == "road" else None
    objects = copy.deepcopy(snapshot["rail_objects"]["elements"]) if mode == "rail" else None
    rail_raw = (
        copy.deepcopy(snapshot["rail_ways"]),
        {el["id"]: el["tags"] for el in objects if el.get("type") == "node" and "tags" in el}, objects,
    ) if mode == "rail" else None
    reset_s = time.perf_counter() - reset_started
    request = AnalysisRequest(
        bbox=bounds, transport_mode=mode, facility_source="osm", output_dir=str(scratch),
        save_artifacts=False, include_geojson_payload=False, osm_facilities_limit=limit,
        knn=knn, max_snap_distance_m=snap_distance,
    )
    network_attempts = []

    def forbid_network(*args, **kwargs):
        network_attempts.append(True)
        raise RuntimeError("Network access is forbidden during a measured run")

    def load_features(service, *args, **kwargs):
        nodes, _ = service.select_warehouse_nodes_from_gdf(features, limit=kwargs.get("limit"))
        return nodes

    def timed_method(cls, name, stage, stack):
        original = getattr(cls, name)

        def wrapped(*args, **kwargs):
            started = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                timings[stage] += time.perf_counter() - started
        replacement = staticmethod(wrapped) if isinstance(inspect.getattr_static(cls, name), staticmethod) else wrapped
        stack.enter_context(patch.object(cls, name, replacement))

    with ExitStack() as stack, redirect_stdout(io.StringIO()):
        stack.enter_context(patch.object(socket.socket, "connect", forbid_network))
        stack.enter_context(patch.object(socket, "create_connection", forbid_network))
        stack.enter_context(patch.object(config, "osm_offline_mode", True))
        if mode == "road":
            # The application may choose either its file or its fixture branch;
            # both receive the same preloaded graph, with no disk parsing inside.
            stack.enter_context(patch.object(RoadNetworkService, "load_graphml", lambda *a, **k: road))
            stack.enter_context(patch.object(RoadNetworkService, "fetch_and_build_from_bbox", lambda *a, **k: road))
            stack.enter_context(patch("graph_service.fixtures.find_fixture_files", return_value=("prepared.graphml", None)))
            stack.enter_context(patch.object(FacilityService, "fetch_from_osm_bbox", load_features))
            for cls, method, stage in (
                (FacilityService, "select_warehouse_nodes_from_gdf", "selection_s"),
                (FacilityService, "snap_to_road_network", "binding_s"),
                (LogisticsGraphService, "calculate_all_routes", "routes_s"),
                (LogisticsGraphService, "build_route_road_graph", "graph_build_s"),
                (LogisticsGraphService, "build_logistics_graph", "legacy_graph_s"),
            ):
                timed_method(cls, method, stage, stack)
        else:
            stack.enter_context(patch.object(RailNetworkService, "fetch_data_from_bbox", lambda *a, **k: rail_raw))
            for cls, method, stage in (
                (RailNetworkService, "build_from_bbox", "network_build_s"),
                (RailNetworkService, "to_routing_graph", "graph_build_s"),
                (RailFacilityService, "extract_station_candidates", "selection_s"),
                (RailFacilityService, "bind_station_anchors", "binding_s"),
            ):
                timed_method(cls, method, stage, stack)
        started = time.perf_counter()
        response = TerritoryAnalysisService(str(scratch)).run_analysis(request)
        if network_attempts or response.status == "error":
            raise RuntimeError(response.error_message or "A measured run attempted network access")
        graph = response.graph_object
        stage = time.perf_counter()
        if mode == "road":
            metrics = GraphMetricsService.calculate_metrics(graph, routes=response.routes)
        else:
            metrics = RailMetricsService.calculate_metrics(response.physical_graph, response.facilities, graph)
        timings["metrics_s"] = time.perf_counter() - stage
        timings["total_compute_s"] = time.perf_counter() - started
        stage = time.perf_counter()
        payload = GraphSerializer.serialize(graph, facilities=response.facilities if mode == "rail" else None).to_dict()
        timings["serialization_s"] = time.perf_counter() - stage
    timings["other_compute_s"] = max(0.0, timings["total_compute_s"] - sum(timings[stage] for stage in STAGES))
    selection = response.summary.get("facility_selection", {})
    candidates = selection.get("osm_candidate_count", response.summary.get("station_candidates_count", 0))
    selected = selection.get("osm_selected_count", len(response.facilities))
    return {
        "case": snapshot["manifest"]["name"], "regions": " | ".join(snapshot["manifest"]["region_names"]),
        "transport": mode, "area_km2": WarehouseSelectionPolicy.from_bounds(bounds, config.facility_selection).area_km2,
        "selection_level": selection.get("level", "preserve_all"), "objects_before": candidates,
        "objects_after": selected, "unknown_area_count": selection.get("osm_unknown_area_count", 0),
        "vertices": graph.number_of_nodes(), "edges": graph.number_of_edges(),
        "physical_segments": len({edge["segment_id"] for edge in payload["edges"] if edge.get("segment_id")}),
        "connected_objects": response.summary.get("connected_hubs_count", response.summary.get("connected_stations_count", 0)),
        "input_network_vertices": snapshot["road_graph"].number_of_nodes() if mode == "road" else len({
            node for way in snapshot["rail_ways"]["elements"] for node in way.get("nodes", [])
        }),
        "status": response.status, "input_reset_s": reset_s, "network_attempts": len(network_attempts),
        "result_sha256": hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest(),
        **timings,
    }


def environment():
    def command(args):
        try:
            return subprocess.check_output(args, cwd=Path(__file__).parent, stderr=subprocess.DEVNULL, text=True).strip()
        except (OSError, subprocess.SubprocessError):
            return None
    tracked = command(["git", "ls-files", "--", "*.py"])
    files = sorted({Path(__file__), *(Path(__file__).parent / name for name in tracked.splitlines())}) if tracked else sorted(Path(__file__).parent.rglob("*.py"))
    source_hash = hashlib.sha256(b"".join(str(p.relative_to(Path(__file__).parent)).encode() + p.read_bytes() for p in files)).hexdigest()
    sysctl = "/usr/sbin/sysctl" if Path("/usr/sbin/sysctl").exists() else "sysctl"
    cpu = os.getenv("BENCHMARK_CPU_NAME") or command([sysctl, "-n", "machdep.cpu.brand_string"]) or platform.processor()
    memory = os.getenv("BENCHMARK_RAM_BYTES") or command([sysctl, "-n", "hw.memsize"])
    model = os.getenv("BENCHMARK_MACHINE_MODEL") or command([sysctl, "-n", "hw.model"])
    return {
        "python": platform.python_version(), "platform": platform.platform(), "architecture": platform.machine(),
        "cpu": cpu, "model": model, "logical_cpus": os.cpu_count(), "memory_bytes": int(memory) if memory else None,
        "hardware_overrides": {key: os.getenv(key) for key in (
            "BENCHMARK_CPU_NAME", "BENCHMARK_RAM_BYTES", "BENCHMARK_MACHINE_MODEL",
        ) if os.getenv(key) is not None},
        "git_commit": command(["git", "rev-parse", "HEAD"]),
        "tracked_changes": bool(command(["git", "status", "--porcelain", "--untracked-files=no"])),
        "python_source_sha256": source_hash,
        "source_hash_scope": "tracked package Python files plus benchmark entrypoint" if tracked else "installed package Python files",
        "dependencies": {name: version(name) for name in ("osmnx", "networkx", "geopandas", "shapely", "scipy")},
        "python_hash_seed": os.getenv("PYTHONHASHSEED"),
        "thread_environment": {key: os.getenv(key) for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")},
    }


def run(paths, output, repeats=3, warmups=1, **settings):
    if repeats < 3 or warmups < 0:
        raise ValueError("Use at least three repeats and a nonnegative warmup count")
    if settings.get("limit", 100) < 1 or (settings.get("knn") is not None and settings["knn"] < 1):
        raise ValueError("Object limit and optional knn must be positive")
    if not math.isfinite(settings.get("snap_distance", 250.0)) or settings.get("snap_distance", 250.0) <= 0:
        raise ValueError("Snap distance must be finite and positive")
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any((output / name).exists() for name in ("runs.csv", "summary.csv", "metadata.json")):
        raise ValueError("Result files already exist; choose a fresh output directory")
    metadata = {"created_at_utc": datetime.now(timezone.utc).isoformat(), "environment": environment(),
                "repeats": repeats, "warmups": warmups, "settings": settings,
                "facility_selection": asdict(config.facility_selection), "snapshots": []}
    rows = []
    names = set()
    for path in paths:
        snapshot = load_snapshot(path)
        if snapshot["manifest"]["name"] in names:
            raise ValueError("Snapshot case names must be unique")
        names.add(snapshot["manifest"]["name"])
        metadata["snapshots"].append({"manifest": snapshot["manifest"], "manifest_sha256": sha256(path),
                                      "input_read_s": snapshot["input_read_s"], "path": snapshot["path"]})
        for mode in snapshot["manifest"]["modes"]:
            expected = None
            for index in range(warmups + repeats):
                row = measure(snapshot, mode, output / "scratch", **settings)
                if expected is not None and row["result_sha256"] != expected:
                    raise RuntimeError("Repeated runs produced different graphs")
                expected = row["result_sha256"]
                if index >= warmups:
                    row["run"] = index - warmups + 1
                    rows.append(row)
                    print(f"{row['case']} {mode} #{row['run']}: {row['total_compute_s']:.3f}s", flush=True)
                    write_csv(output / "runs.csv", rows)
        write_json(output / "metadata.json", metadata)
    summaries = []
    for name, mode in sorted({(row["case"], row["transport"]) for row in rows}):
        group = [row for row in rows if row["case"] == name and row["transport"] == mode]
        summary = {key: group[0][key] for key in (
            "case", "regions", "transport", "area_km2", "selection_level", "objects_before", "objects_after",
            "unknown_area_count", "connected_objects", "input_network_vertices", "vertices", "edges", "physical_segments",
        )}
        summary["repeats"] = len(group)
        for key in (*STAGES, "total_compute_s", "serialization_s", "other_compute_s"):
            summary[f"median_{key}"] = statistics.median(row[key] for row in group)
        summary["min_total_compute_s"] = min(row["total_compute_s"] for row in group)
        summary["max_total_compute_s"] = max(row["total_compute_s"] for row in group)
        summaries.append(summary)
    write_csv(output / "summary.csv", summaries)
    return rows


def write_csv(path, rows):
    with Path(path).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preparation = commands.add_parser("prepare")
    preparation.add_argument("--bbox", nargs=4, type=float, required=True, metavar=("SOUTH", "WEST", "NORTH", "EAST"))
    preparation.add_argument("--name", required=True)
    preparation.add_argument("--region-name", action="append", required=True)
    preparation.add_argument("--modes", nargs="+", choices=("road", "rail"), default=["road", "rail"])
    preparation.add_argument("--output", type=Path, required=True)
    preparation.add_argument("--timeout", type=int, default=60)
    preparation.add_argument("--overpass-url", help="Use one Overpass base URL (without /interpreter)")
    preparation.add_argument("--no-slot-check", action="store_true", help="For mirrors without an Overpass status endpoint")
    preparation.add_argument("--max-query-area-km2", type=float, default=100.0)
    preparation.add_argument("--http-method", choices=("GET", "POST"), default="POST")
    measurement = commands.add_parser("run")
    measurement.add_argument("snapshots", nargs="+", type=Path)
    measurement.add_argument("--output", type=Path, required=True)
    measurement.add_argument("--repeats", type=int, default=3)
    measurement.add_argument("--warmups", type=int, default=1)
    measurement.add_argument("--limit", type=int, default=100)
    measurement.add_argument("--knn", type=int)
    measurement.add_argument("--snap-distance", type=float, default=250.0)
    args = parser.parse_args()
    if args.command == "prepare":
        config.overpass.requests_timeout_sec = args.timeout
        if args.overpass_url:
            config.overpass.mirrors = [args.overpass_url.rstrip("/").removesuffix("/interpreter")]
        if args.no_slot_check:
            ox.settings.overpass_rate_limit = False
        if not math.isfinite(args.max_query_area_km2) or args.max_query_area_km2 <= 0:
            parser.error("max query area must be finite and positive")
        ox.settings.max_query_area_size = args.max_query_area_km2 * 1_000_000
        prepare(args.output, args.name, TerritoryBounds(*args.bbox), args.region_name, args.modes, args.http_method)
    else:
        run(args.snapshots, args.output, args.repeats, args.warmups,
            limit=args.limit, knn=args.knn, snap_distance=args.snap_distance)


if __name__ == "__main__":
    main()
