"""Area-dependent warehouse selection; station selection is unchanged."""

from dataclasses import dataclass
from math import isfinite

import geopandas as gpd
from shapely.geometry import box

from graph_service.config import FacilitySelectionSettings
from graph_service.domain.models import TerritoryBounds


@dataclass(frozen=True)
class WarehouseSelectionPolicy:
    area_km2: float
    settings: FacilitySelectionSettings
    area_source: str = "bbox"

    def __post_init__(self):
        if not isfinite(self.area_km2) or self.area_km2 < 0:
            raise ValueError("Selection area must be finite and nonnegative")

    @classmethod
    def from_bounds(cls, bounds: TerritoryBounds, settings: FacilitySelectionSettings, area_source="bbox"):
        bounds.validate(max_lat_span=180.0, max_lon_span=360.0)
        # Equal-area projection: use metres, not square degrees. Consistent with
        # the warehouse footprints calculated by FacilityService.
        geometry = box(bounds.min_lon, bounds.min_lat, bounds.max_lon, bounds.max_lat)
        area = gpd.GeoSeries([geometry], crs="EPSG:4326").to_crs("EPSG:6933").area.iloc[0]
        return cls(float(area) / 1_000_000, settings, area_source)

    @property
    def level(self):
        if self.area_km2 <= self.settings.detailed_max_area_km2:
            return "detailed"
        if self.area_km2 <= self.settings.regional_max_area_km2:
            return "regional"
        return "coarse"

    @property
    def min_warehouse_area_m2(self):
        return {"detailed": 0.0, "regional": self.settings.regional_min_warehouse_m2,
                "coarse": self.settings.coarse_min_warehouse_m2}[self.level]

    def size_class(self, area, complete=True):
        if not complete or area is None or not isfinite(area) or area <= 0:
            return "unknown"
        if area < self.settings.regional_min_warehouse_m2:
            return "small"
        if area < self.settings.coarse_min_warehouse_m2:
            return "medium"
        return "large"

    def summarize(self, audit, user_count=0):
        candidates = [row for row in audit if row["decision"] in {"selected", "over_limit", "excluded_by_area"}]
        return {
            "level": self.level,
            "area_km2": self.area_km2,
            "area_source": self.area_source,
            "min_warehouse_area_m2": self.min_warehouse_area_m2,
            "osm_candidate_count": len(candidates),
            "osm_selected_count": sum(row["decision"] == "selected" for row in candidates),
            "osm_excluded_by_area_count": sum(row["decision"] == "excluded_by_area" for row in candidates),
            "osm_excluded_by_limit_count": sum(row["decision"] == "over_limit" for row in candidates),
            "osm_unknown_area_count": sum(row.get("warehouse_size_class") == "unknown" for row in candidates),
            "user_preserved_count": user_count,
            "station_policy": "preserve_all",
        }
