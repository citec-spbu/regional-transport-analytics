class OsmCacheStorageError(RuntimeError):
    """The selected persistent OSM cache failed; do not silently bypass it."""
