import os
from math import isfinite
from dataclasses import dataclass, field
from typing import List


@dataclass
class OverpassSettings:
    mirrors: List[str] = field(default_factory=lambda: [
        "https://overpass-api.de/api",
        "https://overpass.kumi.systems/api",
        "https://overpass.private.coffee/api",
        "https://maps.mail.ru/osm/tools/overpass/api",
    ])
    requests_timeout_sec: int = 300


@dataclass
class KafkaSettings:
    bootstrap_servers: str = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
    group_id: str = os.getenv("KAFKA_GROUP_ID", "graph-service-worker")
    commands_topic: str = os.getenv("KAFKA_COMMANDS_TOPIC", "analysis.commands")
    results_topic: str = os.getenv("KAFKA_RESULTS_TOPIC", "analysis.results")


@dataclass
class StorageSettings:
    backend: str = field(default_factory=lambda: os.getenv("WORKER_STORAGE", "memory"))
    dsn: str = field(default_factory=lambda: os.getenv("WORKER_DATABASE_DSN", ""), repr=False)
    pool_min_size: int = field(default_factory=lambda: int(os.getenv("WORKER_DB_POOL_MIN_SIZE", "1")))
    pool_max_size: int = field(default_factory=lambda: int(os.getenv("WORKER_DB_POOL_MAX_SIZE", "4")))
    connect_timeout_sec: int = field(default_factory=lambda: int(os.getenv("WORKER_DB_CONNECT_TIMEOUT", "5")))
    pool_timeout_sec: float = field(default_factory=lambda: float(os.getenv("WORKER_DB_POOL_TIMEOUT", "10")))
    osm_cache_backend: str = field(default_factory=lambda: os.getenv("OSM_CACHE_BACKEND", "file"))
    osm_cache_ttl_seconds: int = field(default_factory=lambda: int(os.getenv("OSM_CACHE_TTL_SECONDS", "604800")))

    def __post_init__(self):
        if self.backend not in {"memory", "postgres"}:
            raise ValueError("WORKER_STORAGE must be memory or postgres")
        if self.osm_cache_backend not in {"file", "postgres"}:
            raise ValueError("OSM_CACHE_BACKEND must be file or postgres")
        if not 1 <= self.pool_min_size <= self.pool_max_size:
            raise ValueError("Database pool sizes must satisfy 1 <= min <= max")
        if self.connect_timeout_sec <= 0 or self.pool_timeout_sec <= 0:
            raise ValueError("Database timeouts must be positive")
        if self.osm_cache_ttl_seconds <= 0:
            raise ValueError("OSM_CACHE_TTL_SECONDS must be positive")

    def require_dsn(self) -> str:
        if not self.dsn.strip():
            raise ValueError("WORKER_DATABASE_DSN is required for PostgreSQL commands")
        return self.dsn


@dataclass(frozen=True)
class FacilitySelectionSettings:
    detailed_max_area_km2: float = field(default_factory=lambda: float(os.getenv("SELECTION_DETAILED_MAX_AREA_KM2", "100")))
    regional_max_area_km2: float = field(default_factory=lambda: float(os.getenv("SELECTION_REGIONAL_MAX_AREA_KM2", "1000")))
    regional_min_warehouse_m2: float = field(default_factory=lambda: float(os.getenv("SELECTION_REGIONAL_MIN_WAREHOUSE_M2", "10000")))
    coarse_min_warehouse_m2: float = field(default_factory=lambda: float(os.getenv("SELECTION_COARSE_MIN_WAREHOUSE_M2", "30000")))

    def __post_init__(self):
        values = (self.detailed_max_area_km2, self.regional_max_area_km2,
                  self.regional_min_warehouse_m2, self.coarse_min_warehouse_m2)
        if any(not isfinite(value) or value <= 0 for value in values):
            raise ValueError("Facility selection thresholds must be finite and positive")
        if self.detailed_max_area_km2 >= self.regional_max_area_km2:
            raise ValueError("Detailed area threshold must be less than regional threshold")
        if self.regional_min_warehouse_m2 > self.coarse_min_warehouse_m2:
            raise ValueError("Regional warehouse threshold must not exceed coarse threshold")


@dataclass
class ServiceConfig:
    data_dir: str = os.getenv("DATA_DIR", "data")
    cache_dir: str = os.getenv("CACHE_DIR", "cache")
    fixtures_dir: str = os.getenv(
        "FIXTURES_DIR",
        os.path.join(os.path.dirname(__file__), "fixtures"),
    )
    osm_offline_mode: bool = os.getenv("OSM_OFFLINE_MODE", "false").lower() in ("true", "1", "yes")
    default_osm_facilities_limit: int = 500
    warehouse_neighbor_radius_m: float = 2000.0
    overpass: OverpassSettings = field(default_factory=OverpassSettings)
    kafka: KafkaSettings = field(default_factory=KafkaSettings)
    storage: StorageSettings = field(default_factory=StorageSettings)
    facility_selection: FacilitySelectionSettings = field(default_factory=FacilitySelectionSettings)


config = ServiceConfig()
