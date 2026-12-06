"""OSM cache storage only: no networking, fixture lookup or pipeline integration."""

import copy
import threading
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from graph_service.db.storage_models import digest, json_copy


class OsmCacheRepository(ABC):
    @staticmethod
    def key(query: str, query_type: str, format_version: int = 1) -> str:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("An exact, nonempty Overpass query is required")
        if not isinstance(query_type, str) or query_type not in {"rail_ways", "rail_objects"}:
            raise ValueError("Unsupported OSM cache query type")
        if not isinstance(format_version, int) or isinstance(format_version, bool) or format_version < 1:
            raise ValueError("format_version must be a positive integer")
        return digest({"query": query, "query_type": query_type, "format_version": format_version})

    def put(self, query: str, query_type: str, bounds: dict, payload: dict,
            ttl_seconds: int, format_version: int = 1) -> str:
        key = self.key(query, query_type, format_version)
        if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds < 1:
            raise ValueError("ttl_seconds must be a positive integer")
        if not isinstance(bounds, dict):
            raise ValueError("Cache bounds must be an object")
        if (not isinstance(payload, dict) or not isinstance(payload.get("elements"), list)
                or payload.get("remark") or payload.get("error")):
            raise ValueError("Only successful Overpass responses with an elements array can be cached")
        self._put(key, query, query_type, json_copy(bounds), json_copy(payload), ttl_seconds, format_version)
        return key

    def get(self, query: str, query_type: str, format_version: int = 1) -> dict | None:
        return self._get(self.key(query, query_type, format_version))

    @abstractmethod
    def _put(self, key, query, query_type, bounds, payload, ttl_seconds, format_version): ...

    @abstractmethod
    def _get(self, key) -> dict | None: ...


class PostgresOsmCacheRepository(OsmCacheRepository):
    def __init__(self, pool):
        self.pool = pool

    def _put(self, key, query, query_type, bounds, payload, ttl_seconds, format_version):
        with self.pool.connection() as conn:
            conn.execute("""
                INSERT INTO worker.osm_cache
                    (cache_key, query_type, query_text, format_version, bounds, payload, fetched_at, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s, now(), now() + %s * interval '1 second')
                ON CONFLICT (cache_key) DO UPDATE SET
                    bounds = EXCLUDED.bounds, payload = EXCLUDED.payload,
                    fetched_at = EXCLUDED.fetched_at, expires_at = EXCLUDED.expires_at
            """, (key, query_type, query, format_version, Jsonb(bounds), Jsonb(payload), ttl_seconds))

    def _get(self, key):
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute("""
                SELECT payload FROM worker.osm_cache WHERE cache_key = %s AND expires_at > now()
            """, (key,)).fetchone()
            return row["payload"] if row is not None else None


class MemoryOsmCacheRepository(OsmCacheRepository):
    def __init__(self, clock=None):
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._entries = {}

    def _put(self, key, query, query_type, bounds, payload, ttl_seconds, format_version):
        with self._lock:
            self._entries[key] = (self._clock() + timedelta(seconds=ttl_seconds), copy.deepcopy(payload))

    def _get(self, key):
        with self._lock:
            entry = self._entries.get(key)
            return copy.deepcopy(entry[1]) if entry and entry[0] > self._clock() else None
