"""Track observed offsets; readiness and Kafka confirmation are separate phases."""

import asyncio


class PartitionOffsetTracker:
    def __init__(self):
        self._pending_offsets = {}
        self._failed_offsets = {}
        self._completed_contexts = {}
        self._last_committed_offset = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _is_valid_ctx(ctx):
        return ctx is not None and all(hasattr(ctx, key) for key in ("topic", "partition", "offset"))

    def _initialize(self, key):
        self._pending_offsets.setdefault(key, set())
        self._failed_offsets.setdefault(key, set())
        self._completed_contexts.setdefault(key, {})

    async def register_pending(self, ctx):
        if not self._is_valid_ctx(ctx):
            return
        key = (ctx.topic, ctx.partition)
        async with self._lock:
            self._initialize(key)
            if ctx.offset > self._last_committed_offset.get(key, -1) and ctx.offset not in self._completed_contexts[key]:
                self._pending_offsets[key].add(ctx.offset)

    async def mark_completed(self, ctx):
        if not self._is_valid_ctx(ctx):
            return ctx
        key = (ctx.topic, ctx.partition)
        async with self._lock:
            self._initialize(key)
            self._pending_offsets[key].discard(ctx.offset)
            self._failed_offsets[key].discard(ctx.offset)
            if ctx.offset > self._last_committed_offset.get(key, -1):
                self._completed_contexts[key][ctx.offset] = ctx
            return self._calculate_committable_locked(key)

    async def mark_failed(self, ctx):
        if not self._is_valid_ctx(ctx):
            return
        key = (ctx.topic, ctx.partition)
        async with self._lock:
            self._initialize(key)
            self._pending_offsets[key].discard(ctx.offset)
            self._completed_contexts[key].pop(ctx.offset, None)
            if ctx.offset > self._last_committed_offset.get(key, -1):
                self._failed_offsets[key].add(ctx.offset)

    def _calculate_committable_locked(self, key):
        barriers = self._pending_offsets[key] | self._failed_offsets[key]
        last = self._last_committed_offset.get(key, -1)
        candidates = [offset for offset in self._completed_contexts[key]
                      if offset > last and (not barriers or offset < min(barriers))]
        # Kafka offsets may have gaps (e.g. compacted records). Only observed pending
        # messages are barriers; never invent missing records between numeric offsets.
        return self._completed_contexts[key][max(candidates)] if candidates else None

    async def confirm_committed(self, ctx):
        """Called only after transport.commit succeeds, serialized by the caller."""
        if not self._is_valid_ctx(ctx):
            return
        key = (ctx.topic, ctx.partition)
        async with self._lock:
            self._initialize(key)
            candidate = self._calculate_committable_locked(key)
            if candidate is None or ctx.offset > candidate.offset:
                raise ValueError("Cannot confirm an offset beyond the ready boundary")
            self._last_committed_offset[key] = max(ctx.offset, self._last_committed_offset.get(key, -1))
            for offset in list(self._completed_contexts[key]):
                if offset <= ctx.offset:
                    del self._completed_contexts[key][offset]
