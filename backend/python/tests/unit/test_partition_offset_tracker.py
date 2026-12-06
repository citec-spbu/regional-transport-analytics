import unittest
from graph_service.kafka.offset_tracker import PartitionOffsetTracker


class MockMessageContext:
    def __init__(self, topic: str, partition: int, offset: int, key: str = ""):
        self.topic = topic
        self.partition = partition
        self.offset = offset
        self.key = key


class TestPartitionOffsetTracker(unittest.IsolatedAsyncioTestCase):
    """
    Юнит-тесты PartitionOffsetTracker:
    Проверяет монотонность коммитов и защиту от перескакивания (leapfrogging) оффсетов в Kafka.
    """

    async def asyncSetUp(self):
        self.tracker = PartitionOffsetTracker()

    async def test_sequential_commits(self):
        """Проверяет штатный последовательный коммит оффсетов 1, 2, 3."""
        c1 = MockMessageContext("topic-a", 0, 1)
        c2 = MockMessageContext("topic-a", 0, 2)
        c3 = MockMessageContext("topic-a", 0, 3)

        await self.tracker.register_pending(c1)
        await self.tracker.register_pending(c2)
        await self.tracker.register_pending(c3)

        r1 = await self.tracker.mark_completed(c1)
        self.assertIsNotNone(r1)
        self.assertEqual(r1.offset, 1)

        r2 = await self.tracker.mark_completed(c2)
        self.assertIsNotNone(r2)
        self.assertEqual(r2.offset, 2)

        r3 = await self.tracker.mark_completed(c3)
        self.assertIsNotNone(r3)
        self.assertEqual(r3.offset, 3)

    async def test_out_of_order_leapfrog_prevention(self):
        """
        Проверяет защиту от перескакивания при несинхронном завершении задач:
        Если оффсет 2 и 3 завершаются раньше оффсета 1, они ждут в памяти и не коммитятся в Kafka.
        Как только оффсет 1 завершается, коммитится максимальный непрерывный оффсет 3.
        """
        c1 = MockMessageContext("topic-a", 0, 1)
        c2 = MockMessageContext("topic-a", 0, 2)
        c3 = MockMessageContext("topic-a", 0, 3)

        await self.tracker.register_pending(c1)
        await self.tracker.register_pending(c2)
        await self.tracker.register_pending(c3)

        # 2 завершился раньше 1
        r2 = await self.tracker.mark_completed(c2)
        self.assertIsNone(r2, "Оффсет 2 не должен коммититься, пока 1 ожидает завершения!")

        # 3 завершился раньше 1
        r3 = await self.tracker.mark_completed(c3)
        self.assertIsNone(r3, "Оффсет 3 не должен коммититься, пока 1 ожидает завершения!")

        # 1 наконец завершился -> должны закоммитить сразу до оффсета 3
        r1 = await self.tracker.mark_completed(c1)
        self.assertIsNotNone(r1)
        self.assertEqual(r1.offset, 3, "Должен быть закоммичен максимальный непрерывный оффсет 3")

    async def test_failure_barrier(self):
        """
        Проверяет установку барьера при сбое:
        Если оффсет 1 упал с ошибкой (mark_failed), а оффсет 2 успешно завершился,
        оффсет 2 НИ В КОЕМ СЛУЧАЕ не должен быть закоммичен, чтобы Kafka не перепрыгнула через 1!
        """
        c1 = MockMessageContext("topic-a", 0, 1)
        c2 = MockMessageContext("topic-a", 0, 2)

        await self.tracker.register_pending(c1)
        await self.tracker.register_pending(c2)

        # 2 завершился успешно
        r2 = await self.tracker.mark_completed(c2)
        self.assertIsNone(r2)

        # 1 упал с ошибкой
        await self.tracker.mark_failed(c1)

        # Проверяем, что оффсет 2 так и не закоммичен в Kafka
        self.assertNotIn(("topic-a", 0), self.tracker._last_committed_offset)

    async def test_independent_partitions(self):
        """Проверяет, что разные партиции отслеживаются полностью независимо."""
        p0_c1 = MockMessageContext("topic-a", 0, 1)
        p1_c1 = MockMessageContext("topic-a", 1, 1)

        await self.tracker.register_pending(p0_c1)
        await self.tracker.register_pending(p1_c1)

        # Завершение в партиции 1 коммитится независимо от партиции 0
        r_p1 = await self.tracker.mark_completed(p1_c1)
        self.assertIsNotNone(r_p1)
        self.assertEqual(r_p1.partition, 1)
        self.assertEqual(r_p1.offset, 1)

    async def test_candidate_remains_retryable_until_kafka_confirms(self):
        ctx = MockMessageContext("topic-a", 0, 1)
        await self.tracker.register_pending(ctx)
        self.assertEqual(await self.tracker.mark_completed(ctx), ctx)
        self.assertNotIn(("topic-a", 0), self.tracker._last_committed_offset)
        self.assertEqual(await self.tracker.mark_completed(ctx), ctx)
        await self.tracker.confirm_committed(ctx)
        self.assertEqual(self.tracker._last_committed_offset["topic-a", 0], 1)
        self.assertIsNone(await self.tracker.mark_completed(ctx))

    async def test_observed_offset_gaps_are_not_unfinished_messages(self):
        first = MockMessageContext("topic-a", 0, 1)
        later = MockMessageContext("topic-a", 0, 4)
        await self.tracker.register_pending(first)
        await self.tracker.register_pending(later)
        self.assertIsNone(await self.tracker.mark_completed(later))
        self.assertEqual(await self.tracker.mark_completed(first), later)
