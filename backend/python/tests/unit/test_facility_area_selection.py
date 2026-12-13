import math
import json

import pytest

from graph_service.config import FacilitySelectionSettings
from graph_service.domain.facility_selection import WarehouseSelectionPolicy
from graph_service.domain.models import TerritoryBounds
from graph_service.algorithms.facility_service import FacilityService, WarehouseInput


@pytest.mark.parametrize("area,level,minimum", [
    (0, "detailed", 0), (100, "detailed", 0), (100.001, "regional", 10000),
    (1000, "regional", 10000), (1000.001, "coarse", 30000),
])
def test_area_level_boundaries(area, level, minimum):
    policy = WarehouseSelectionPolicy(area, FacilitySelectionSettings())
    assert policy.level == level
    assert policy.min_warehouse_area_m2 == minimum


def test_equal_area_measurement_depends_on_latitude():
    settings = FacilitySelectionSettings()
    equator = WarehouseSelectionPolicy.from_bounds(TerritoryBounds(0, 0, 1, 1), settings)
    north = WarehouseSelectionPolicy.from_bounds(TerritoryBounds(60, 0, 61, 1), settings)
    assert 12000 < equator.area_km2 < 12500
    assert 6000 < north.area_km2 < 6200


@pytest.mark.parametrize("values", [
    {"detailed_max_area_km2": 0}, {"regional_max_area_km2": 100},
    {"regional_min_warehouse_m2": 40000}, {"coarse_min_warehouse_m2": math.nan},
    {"detailed_max_area_km2": math.inf},
])
def test_invalid_thresholds_rejected(values):
    with pytest.raises(ValueError):
        FacilitySelectionSettings(**values)


def test_thresholds_read_from_environment(monkeypatch):
    monkeypatch.setenv("SELECTION_DETAILED_MAX_AREA_KM2", "50")
    monkeypatch.setenv("SELECTION_REGIONAL_MIN_WAREHOUSE_M2", "5000")
    policy = WarehouseSelectionPolicy(75, FacilitySelectionSettings())
    assert policy.level == "regional"
    assert policy.min_warehouse_area_m2 == 5000


def warehouse(osm_id, area, tags=None, parents=()):
    return WarehouseInput(osm_id, tags or {"building": "warehouse"}, 59.0, 30.0, area, parents)


def test_filter_precedes_limit_and_preserves_unknown_size():
    policy = WarehouseSelectionPolicy(500, FacilitySelectionSettings())
    selected, audit = FacilityService.select_warehouses([
        warehouse("small", 9999), warehouse("medium", 10000),
        warehouse("large", 30000), warehouse("unknown", None),
    ], selection_policy=policy, limit=2)
    rows = {r["osm_id"]: r for r in audit}
    assert rows["small"]["decision"] == "excluded_by_area"
    assert rows["unknown"]["decision"] == "over_limit"
    assert {r["identification_basis"]["warehouse_size_class"] for r in selected} == {"medium", "large"}
    summary = policy.summarize(audit)
    assert summary["osm_candidate_count"] == 4
    assert summary["osm_excluded_by_area_count"] == 1
    assert summary["osm_unknown_area_count"] == 1
    assert summary["osm_excluded_by_limit_count"] == 1

    selected, _ = FacilityService.select_warehouses([
        warehouse("unknown", None), warehouse("invalid", math.nan), warehouse("small", 2),
    ], selection_policy=policy)
    assert len(selected) == 2
    assert all(r["identification_basis"]["warehouse_size_class"] == "unknown" for r in selected)


@pytest.mark.parametrize("child_areas,expected_count,expected_class", [
    ([15000, 15000], 1, "large"), ([1000, 1000], 0, None), ([1000, None], 1, "unknown"),
])
def test_complex_uses_building_sum_not_site_area(child_areas, expected_count, expected_class):
    policy = WarehouseSelectionPolicy(2000, FacilitySelectionSettings())
    selected, _ = FacilityService.select_warehouses([
        warehouse("site", 1_000_000, {"industrial": "warehouse", "operator": "A"}),
        *[warehouse(str(i), area, {"building": "warehouse", "operator": "A"}, ("site",))
          for i, area in enumerate(child_areas)],
    ], selection_policy=policy)
    assert len(selected) == expected_count
    if selected:
        basis = selected[0]["identification_basis"]
        assert basis["warehouse_size_class"] == expected_class
        assert basis["warehouse_area_m2"] == sum(a for a in child_areas if a is not None)


def test_coordinate_only_fixture_reports_unknown_sizes_before_count_limit(tmp_path):
    fixture = tmp_path / "points.json"
    fixture.write_text(json.dumps([
        {"id": str(i), "name": "Warehouse", "lat": 59.0, "lon": 30.0, "type": "warehouse"}
        for i in range(2)
    ]))
    policy = WarehouseSelectionPolicy(2000, FacilitySelectionSettings())
    service = FacilityService(str(tmp_path), selection_policy=policy)
    nodes = service._load_facilities_from_fixture(str(fixture), limit=1)
    assert len(nodes) == 1
    assert nodes[0].identification_basis["warehouse_size_class"] == "unknown"
    summary = policy.summarize(service.last_audit_log)
    assert summary["osm_unknown_area_count"] == 2
    assert summary["osm_excluded_by_area_count"] == 0
    assert summary["osm_excluded_by_limit_count"] == 1
