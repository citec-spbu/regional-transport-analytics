import asyncio
from typing import Dict, Set, Tuple, Optional, Any


class PartitionOffsetTracker:
    """
    Отслеживает монотонность и непрерывность подтверждения оффсетов по каждой партиции (topic, partition).
    Предотвращает 'перескакивание' оффсетов (leapfrogging) при асинхронном или параллельном выполнении задач.

    Принцип работы:
    1. При чтении сообщения из Kafka вызывается register_pending(ctx):
       оффсет добавляется в список ожидающих выполнения по данной партиции.
    2. При завершении обработки задачи вызывается mark_completed(ctx):
       оффсет удаляется из pending и добавляется в completed.
    3. Метод _calculate_committable_locked(key) возвращает контекст с максимальным непрерывным оффсетом,
       перед которым НЕТ незавершённых (pending) или упавших (failed) сообщений в этой партиции:
       - Если более раннее сообщение всё ещё выполняется (pending), текущий завершённый оффсет
         НЕ коммитится в Kafka (ждёт завершения более раннего).
       - Когда более раннее сообщение завершается, возвращается максимальный непрерывно готовый оффсет.
       - Если более раннее сообщение упало с ошибкой (mark_failed), коммит в этой партиции останавливается
         и никогда не перепрыгнет через него, сохраняя возможность ретрая в Kafka.
    """

    def __init__(self):
        # (topic, partition) -> set of pending offsets currently in processing
        self._pending_offsets: Dict[Tuple[str, int], Set[int]] = {}
        # (topic, partition) -> set of failed offsets acting as barriers
        self._failed_offsets: Dict[Tuple[str, int], Set[int]] = {}
        # (topic, partition) -> dict of offset -> ctx for completed messages awaiting commit
        self._completed_contexts: Dict[Tuple[str, int], Dict[int, Any]] = {}
        # (topic, partition) -> last committed offset integer
        self._last_committed_offset: Dict[Tuple[str, int], int] = {}
        self._lock = asyncio.Lock()

    def _is_valid_ctx(self, ctx: Optional[Any]) -> bool:
        return (
            ctx is not None
            and hasattr(ctx, "topic")
            and hasattr(ctx, "partition")
            and hasattr(ctx, "offset")
        )

    async def register_pending(self, ctx: Optional[Any]) -> None:
        """Регистрирует входящее сообщение как ожидающее обработки."""
        if not self._is_valid_ctx(ctx):
            return

        key = (ctx.topic, ctx.partition)
        async with self._lock:
            if key not in self._pending_offsets:
                self._pending_offsets[key] = set()
                self._failed_offsets[key] = set()
                self._completed_contexts[key] = {}
            self._pending_offsets[key].add(ctx.offset)

    async def mark_completed(self, ctx: Optional[Any]) -> Optional[Any]:
        """
        Помечает оффсет как успешно завершённый.
        Возвращает контекст максимального непрерывного оффсета, который можно безопасно
        закоммитить в Kafka, либо None, если коммит должен подождать завершения более ранних задач.
        """
        if not self._is_valid_ctx(ctx):
            return ctx

        key = (ctx.topic, ctx.partition)
        async with self._lock:
            if key not in self._pending_offsets:
                self._pending_offsets[key] = set()
                self._failed_offsets[key] = set()
                self._completed_contexts[key] = {}

            self._pending_offsets[key].discard(ctx.offset)
            self._completed_contexts[key][ctx.offset] = ctx

            return self._calculate_committable_locked(key)

    async def mark_failed(self, ctx: Optional[Any]) -> None:
        """
        Вызывается при неустранимом сбое обработки/публикации сообщения.
        Удаляет сообщение из pending и помещает в failed (барьер).
        Предотвращает коммит последующих оффсетов через это сообщение.
        """
        if not self._is_valid_ctx(ctx):
            return

        key = (ctx.topic, ctx.partition)
        async with self._lock:
            if key not in self._pending_offsets:
                self._pending_offsets[key] = set()
                self._failed_offsets[key] = set()
                self._completed_contexts[key] = {}

            self._pending_offsets[key].discard(ctx.offset)
            self._failed_offsets[key].add(ctx.offset)

    def _calculate_committable_locked(self, key: Tuple[str, int]) -> Optional[Any]:
        pending = self._pending_offsets.get(key, set())
        failed = self._failed_offsets.get(key, set())
        completed = self._completed_contexts.get(key, {})
        last_committed = self._last_committed_offset.get(key, -1)

        # Любой pending или failed оффсет является барьером, через который нельзя коммитить
        barriers = pending.union(failed)
        if barriers:
            min_barrier = min(barriers)
            candidates = [o for o in completed if o < min_barrier and o > last_committed]
        else:
            candidates = [o for o in completed if o > last_committed]

        if not candidates:
            return None

        # Проверяем непрерывность цепочки от (last_committed + 1)
        start_offset = (last_committed + 1) if last_committed >= 0 else min(candidates)
        max_contiguous = None
        curr = start_offset
        while curr in completed:
            max_contiguous = curr
            curr += 1

        if max_contiguous is None or max_contiguous <= last_committed:
            return None

        best_ctx = completed[max_contiguous]
        self._last_committed_offset[key] = max_contiguous

        # Очищаем все завершенные контексты до max_contiguous включительно
        for o in list(completed.keys()):
            if o <= max_contiguous:
                del completed[o]

        return best_ctx
