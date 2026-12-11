from graph_service.algorithms.rail_facility_service import RailFacilityService
from graph_service.domain.models import RailFacility
from graph_service.domain.station_selection import StationSelectionPolicy


def facility(fid, tags):
    return RailFacility(fid, fid, 59.0, 30.0, source_tags=tags)


def test_detailed_level_keeps_stops_and_classifies_roles():
    service = RailFacilityService(storage_dir="/tmp/rta-station-selection-test")
    stations = [
        facility("hub", {"railway": "station", "name": "Hub", "uic_ref": "1"}),
        facility("stop", {"railway": "stop", "name": "Stop"}),
    ]
    selected = service.select_stations(stations, StationSelectionPolicy(10.0))
    assert selected == stations
    assert service.last_selection_summary["level"] == "detailed"
    assert stations[0].selection_role == "passenger_hub"
    assert stations[1].selection_role == "station"


def test_regional_level_excludes_basic_stop_but_keeps_station():
    service = RailFacilityService(storage_dir="/tmp/rta-station-selection-test")
    stations = [
        facility("hub", {"railway": "station", "name": "Hub"}),
        facility("stop", {"railway": "stop"}),
    ]
    selected = service.select_stations(stations, StationSelectionPolicy(200.0))
    assert [station.facility_id for station in selected] == ["hub"]
    assert service.last_selection_summary == {
        "level": "regional",
        "area_km2": 200.0,
        "candidates": 2,
        "selected": 1,
        "excluded_by_level": 1,
        "unknown_attributes": 0,
    }
