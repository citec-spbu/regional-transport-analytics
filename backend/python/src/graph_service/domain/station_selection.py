from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Tuple


@dataclass(frozen=True)
class StationSelectionPolicy:
    """Conservative, tag-based station filtering for large territories."""

    area_km2: float
    detailed_max_area_km2: float = 100.0
    regional_max_area_km2: float = 1000.0

    @property
    def level(self) -> str:
        if self.area_km2 <= self.detailed_max_area_km2:
            return "detailed"
        if self.area_km2 <= self.regional_max_area_km2:
            return "regional"
        return "coarse"

    @staticmethod
    def classify(tags: Dict[str, Any]) -> Tuple[str, float, str]:
        railway = str(tags.get("railway", "")).lower()
        cargo = str(tags.get("cargo", "")).lower() in {"yes", "true", "1"}
        freight = str(tags.get("station", "")).lower() == "freight" or cargo
        named = bool(tags.get("name"))
        official = bool(tags.get("uic_ref") or tags.get("wikidata") or tags.get("wikipedia"))
        if freight:
            return "freight", 0.8 if official else 0.7, "freight_tags"
        if railway == "station" and official:
            return "passenger_hub", 1.0, "official_station_tags"
        if railway == "station" or named:
            return "station", 0.7, "station_or_named"
        return "stop", 0.3, "basic_stop"

    def select(self, facilities: Iterable[Any]) -> Tuple[List[Any], Dict[str, Any]]:
        items = list(facilities)
        selected: List[Any] = []
        excluded = 0
        for facility in items:
            role, score, reason = self.classify(getattr(facility, "source_tags", {}) or {})
            facility.selection_role = role
            facility.importance_score = score
            facility.selection_reason = reason
            keep = self.level == "detailed" or role in {"station", "passenger_hub", "freight"}
            if keep:
                selected.append(facility)
            else:
                excluded += 1
        return selected, {
            "level": self.level,
            "area_km2": self.area_km2,
            "candidates": len(items),
            "selected": len(selected),
            "excluded_by_level": excluded,
            "unknown_attributes": sum(1 for f in items if not getattr(f, "source_tags", {})),
        }
