from tests.identifiers import uuid_for
from tests.worker_storage_support import wait_until
import asyncio
import unittest
from unittest.mock import patch, MagicMock

import networkx as nx
from graph_service.config import config
from graph_service.kafka import (
    AnalysisWorker,
    MockKafkaTransport,
    EventType,
    TaskStatus,
    ErrorCode,
)
from graph_service.domain.models import (
    AnalysisResponse,
    AnalysisStatus,
    RailFacility,
    RailConnectionStatus,
)


class TestWorkerMultiTransportE2E(unittest.IsolatedAsyncioTestCase):
    """
    Интеграционный E2E-тест параллельного стриминга нескольких видов транспорта (Спринт 6, PR #117).
    Проверяет:
    1. Одновременный запуск ['road', 'rail'] из одной команды START.
    2. Раздельный стриминг STATUS: running для каждого транспорта.
    3. Независимую отправку RESULT для каждого вида транспорта по мере готовности (streaming).
    4. Изоляцию сбоев: падение дорожного анализа не мешает успешной отправке ЖД анализа.
    5. Корректную отмену CANCEL всех параллельных подзадач.
    6. Фиксацию оффсета (Manual Commit) строго после завершения всех запрошенных транспортов.
    """

    async def asyncSetUp(self):
        self.transport = MockKafkaTransport()
        self.worker = AnalysisWorker(transport=self.transport)

    async def asyncTearDown(self):
        await self.worker.stop()

    async def _wait_for_results_and_commit(self, worker_task, result_count, timeout=5, offset=None):
        # RESULT becomes visible before the asynchronous delivery mark and commit finish.
        def ready():
            results = [m for _, m in self.transport.get_sent_messages("analysis.results")
                       if m.get("type") == EventType.RESULT.value]
            committed = self.transport.get_committed_messages()
            return (len(results) >= result_count and bool(committed)
                    and (offset is None or any(c.offset >= offset for c in committed)))

        await wait_until(ready, task=worker_task, timeout=timeout)

    def _create_mock_road_response(self) -> AnalysisResponse:
        """Создает валидный тестовый результат автомобильного графа."""
        road_graph = nx.MultiDiGraph()
        road_graph.graph["transport_mode"] = "road"
        road_graph.graph["routes"] = [{"route_id": "r1", "length_m": 500.0}]

        road_graph.add_node("wh_1", object_type="warehouse", x=30.38, y=59.80, name="Склад 1")
        road_graph.add_node("rn_1", object_type="road_node", x=30.39, y=59.81)
        road_graph.add_edge(
            "wh_1",
            "rn_1",
            key=0,
            edge_type="access_connector",
            length_m=120.0,
            transport_mode="road",
        )
        road_graph.add_edge(
            "rn_1",
            "wh_1",
            key=0,
            edge_type="access_connector",
            length_m=120.0,
            transport_mode="road",
        )

        return AnalysisResponse(
            status=AnalysisStatus.SUCCESS.value,
            graph_object=road_graph,
            routes=[{"route_id": "r1"}],
        )

    async def test_multi_transport_concurrent_streaming_results(self):
        """
        Проверяет, что при запросе transports=['road', 'rail'] воркер отправляет
        два независимых сообщения RESULT (по одному для каждого вида транспорта),
        каждое со своим transport_type ('road' и 'rail') и своими метриками.
        """
        worker_task = asyncio.create_task(self.worker.start())

        start_cmd = {
            "message_id": uuid_for("msg-multi-001"),
            "job_id": uuid_for("job-multi-streaming-001"),
            "type": "START",
            "payload": {
                "area": {
                    "first_point": {"latitude": 59.7950, "longitude": 30.3850},
                    "second_point": {"latitude": 59.8240, "longitude": 30.4410},
                },
                "transports": ["road", "rail"],
                "facilities": [
                    {
                        "id": "station:1377619868",
                        "name": "Шушары",
                        "lat": 59.816667,
                        "lon": 30.383333,
                        "anchor_node_ids": ["1377619868"],
                    }
                ],
            },
        }

        # Мокаем road на быстрый возврат, а rail оставляем на реальных оффлайн-фикстурах Шушар
        original_run_analysis = self.worker.analysis_service.run_analysis

        def side_effect_analysis(req, token=None):
            if req.transport_mode == "road":
                return self._create_mock_road_response()
            return original_run_analysis(req, token)

        with patch.object(self.worker.analysis_service, "run_analysis", side_effect=side_effect_analysis), \
             patch.object(config, "osm_offline_mode", True):

            await self.transport.put_test_command(
                "analysis.commands", uuid_for("job-multi-streaming-001"), start_cmd
            )

            await self._wait_for_results_and_commit(worker_task, result_count=2)

        sent_messages = [m for _, m in self.transport.get_sent_messages("analysis.results")]

        # 1. Проверяем наличие событий STATUS: running для каждого транспорта
        status_running = [
            m for m in sent_messages
            if m.get("type") == EventType.STATUS.value and m.get("payload", {}).get("status") == TaskStatus.RUNNING.value
        ]
        running_transports = {m.get("transport_type") for m in status_running}
        self.assertIn("road", running_transports)
        self.assertIn("rail", running_transports)

        # 2. Проверяем наличие двух независимых RESULT: completed
        results = [
            m for m in sent_messages
            if m.get("type") == EventType.RESULT.value
        ]
        self.assertEqual(len(results), 2, "Должно быть отправлено ровно 2 сообщения RESULT")

        results_by_transport = {m.get("transport_type"): m for m in results}
        self.assertIn("road", results_by_transport)
        self.assertIn("rail", results_by_transport)

        # Проверяем дорожный результат
        road_res = results_by_transport["road"]
        self.assertEqual(road_res["job_id"], uuid_for("job-multi-streaming-001"))
        self.assertEqual(road_res["payload"]["status"], TaskStatus.COMPLETED.value)
        self.assertGreater(len(road_res["payload"]["graph"]["nodes"]), 0)
        road_metric_names = {m["name"] for m in road_res["payload"]["metrics"]}
        self.assertIn("warehouse_count", road_metric_names)

        # Проверяем железнодорожный результат (на оффлайн фикстурах Шушар)
        rail_res = results_by_transport["rail"]
        self.assertEqual(rail_res["job_id"], uuid_for("job-multi-streaming-001"))
        self.assertEqual(rail_res["payload"]["status"], TaskStatus.COMPLETED.value)
        self.assertGreater(len(rail_res["payload"]["graph"]["nodes"]), 0)
        rail_metric_names = {m["name"] for m in rail_res["payload"]["metrics"]}
        self.assertIn("total_rail_length_km", rail_metric_names)
        self.assertIn("station_count", rail_metric_names)

        # Проверяем, что ID сообщений разные
        self.assertNotEqual(road_res["message_id"], rail_res["message_id"])

        # Проверяем, что оффсет команды START закоммичен строго после успешной публикации всех веток
        committed = self.transport.get_committed_messages()
        self.assertEqual(len(committed), 1, "Оффсет START должен быть закоммичен после успешного завершения всех транспортов")

        await self.worker.stop()
        worker_task.cancel()

    async def test_multi_transport_failure_isolation(self):
        """
        Проверяет изоляцию сбоев: если дорожный анализ падает с ошибкой,
        железнодорожный анализ успешно завершается и отправляет RESULT: completed,
        а дорожный отправляет RESULT: failed со своим transport_type='road'.
        """
        worker_task = asyncio.create_task(self.worker.start())

        start_cmd = {
            "message_id": uuid_for("msg-multi-fail-001"),
            "job_id": uuid_for("job-multi-failure-isolation"),
            "type": "START",
            "payload": {
                "area": {
                    "first_point": {"latitude": 59.7950, "longitude": 30.3850},
                    "second_point": {"latitude": 59.8240, "longitude": 30.4410},
                },
                "transports": ["road", "rail"],
            },
        }

        original_run_analysis = self.worker.analysis_service.run_analysis

        def side_effect_failure(req, token=None):
            if req.transport_mode == "road":
                return AnalysisResponse(
                    status=AnalysisStatus.ERROR.value,
                    error_message="Включен оффлайн-режим, фикстура дорог отсутствует",
                )
            return original_run_analysis(req, token)

        commit_started = asyncio.Event()
        allow_commit = asyncio.Event()
        original_commit = self.transport.commit

        async def gated_commit(context=None):
            commit_started.set()
            await allow_commit.wait()
            await original_commit(context)

        with patch.object(self.worker.analysis_service, "run_analysis", side_effect=side_effect_failure), \
             patch.object(config, "osm_offline_mode", True), \
             patch.object(self.transport, "commit", side_effect=gated_commit):

            await self.transport.put_test_command(
                "analysis.commands", uuid_for("job-multi-failure-isolation"), start_cmd
            )

            try:
                await wait_until(commit_started.is_set, task=worker_task, timeout=5)
                results_before_ack = [m for _, m in self.transport.get_sent_messages("analysis.results")
                                      if m.get("type") == EventType.RESULT.value]
                self.assertEqual(len(results_before_ack), 2)
                self.assertEqual(self.transport.get_committed_messages(), [])
            finally:
                allow_commit.set()
            await self._wait_for_results_and_commit(worker_task, result_count=2)

        sent_messages = [m for _, m in self.transport.get_sent_messages("analysis.results")]
        results = [m for m in sent_messages if m.get("type") == EventType.RESULT.value]
        self.assertEqual(len(results), 2)

        results_by_transport = {m.get("transport_type"): m for m in results}

        # Road упал
        road_res = results_by_transport["road"]
        self.assertEqual(road_res["payload"]["status"], TaskStatus.FAILED.value)
        self.assertEqual(road_res["payload"]["error"]["code"], ErrorCode.OSM_UNAVAILABLE.value)

        # Rail успешно завершился
        rail_res = results_by_transport["rail"]
        self.assertEqual(rail_res["payload"]["status"], TaskStatus.COMPLETED.value)
        self.assertGreater(len(rail_res["payload"]["graph"]["nodes"]), 0)

        # Проверяем, что оффсет закоммичен, так как обе ветки отчитались в Kafka (одна completed, одна failed)
        committed = self.transport.get_committed_messages()
        self.assertEqual(len(committed), 1, "Оффсет START должен быть закоммичен при успешной отправке отчетов всех веток")

        await self.worker.stop()
        worker_task.cancel()

    async def test_multi_transport_cancellation(self):
        """
        Проверяет отмену нескольких параллельных подзадач при получении команды CANCEL:
        обе ветки отменяются, публикуется одно сохранённое событие отмены всей задачи.
        """
        worker_task = asyncio.create_task(self.worker.start())

        start_cmd = {
            "message_id": uuid_for("msg-multi-cancel-001"),
            "job_id": uuid_for("job-multi-cancel-e2e"),
            "type": "START",
            "payload": {
                "area": {
                    "first_point": {"latitude": 59.7950, "longitude": 30.3850},
                    "second_point": {"latitude": 59.8240, "longitude": 30.4410},
                },
                "transports": ["road", "rail"],
            },
        }

        cancel_cmd = {
            "message_id": uuid_for("msg-multi-cancel-002"),
            "job_id": uuid_for("job-multi-cancel-e2e"),
            "type": "CANCEL",
            "payload": {},
        }

        # Имитируем долгие вычисления, проверяющие CancellationToken
        def slow_analysis(req, token=None):
            for _ in range(50):
                if token:
                    token.check_cancelled()
                import time
                time.sleep(0.05)
            return self._create_mock_road_response()

        with patch.object(self.worker.analysis_service, "run_analysis", side_effect=slow_analysis):
            await self.transport.put_test_command(
                "analysis.commands", uuid_for("job-multi-cancel-e2e"), start_cmd
            )

            # Даем воркеру начать вычисления
            await asyncio.sleep(0.15)

            # Посылаем CANCEL
            await self.transport.put_test_command(
                "analysis.commands", uuid_for("job-multi-cancel-e2e"), cancel_cmd
            )

            # Ждем обработки отмены
            for _ in range(30):
                await asyncio.sleep(0.1)
                sent = self.transport.get_sent_messages("analysis.results")
                canceled_count = sum(
                    1 for _, m in sent
                    if m.get("type") == EventType.STATUS.value and m.get("payload", {}).get("status") == TaskStatus.CANCELED.value
                )
                if canceled_count >= 1:
                    break

        sent_messages = [m for _, m in self.transport.get_sent_messages("analysis.results")]
        canceled_statuses = [
            m for m in sent_messages
            if m.get("type") == EventType.STATUS.value and m.get("payload", {}).get("status") == TaskStatus.CANCELED.value
        ]
        self.assertEqual(len(canceled_statuses), 1)
        self.assertIsNone(canceled_statuses[0].get("transport_type"))
        job = self.worker.repository.get_job(start_cmd["job_id"])
        self.assertEqual({b["transport_type"]: b["status"] for b in job["branches"]},
                         {"road": "canceled", "rail": "canceled"})

        await self.worker.stop()
        worker_task.cancel()

    async def test_multi_transport_kafka_publish_failure_aborts_commit(self):
        """
        Проверяет защиту от потери результата (замечание к PR #115):
        Если отправка в Kafka падает для одного из транспортов (даже при попытке отправить RESULT: failed),
        воркер ни в коем случае НЕ коммитит оффсет команды START!
        Оффсет должен остаться нескоммиченным, чтобы Go не зависал и Kafka могла передоставить задачу.
        """
        worker_task = asyncio.create_task(self.worker.start())

        start_cmd = {
            "message_id": uuid_for("msg-multi-publish-fail-001"),
            "job_id": uuid_for("job-multi-publish-fail"),
            "type": "START",
            "payload": {
                "area": {
                    "first_point": {"latitude": 59.7950, "longitude": 30.3850},
                    "second_point": {"latitude": 59.8240, "longitude": 30.4410},
                },
                "transports": ["road", "rail"],
            },
        }

        original_send_event = self.worker.producer.send_event

        async def failing_send_event(envelope):
            # Если отправляется RESULT для road - имитируем фатальный сбой сети/Kafka
            if envelope.type == EventType.RESULT.value and envelope.transport_type == "road":
                raise ConnectionResetError("Kafka broker connection lost while sending road RESULT")
            return await original_send_event(envelope)

        with patch.object(self.worker.analysis_service, "run_analysis", return_value=self._create_mock_road_response()), \
             patch.object(self.worker.producer, "send_event", side_effect=failing_send_event):

            await self.transport.put_test_command(
                "analysis.commands", uuid_for("job-multi-publish-fail"), start_cmd
            )

            # Ждем завершения подзадач
            for _ in range(40):
                await asyncio.sleep(0.1)
                results = [
                    m for _, m in self.transport.get_sent_messages("analysis.results")
                    if m.get("type") == EventType.RESULT.value
                ]
                if len(results) >= 1:
                    await asyncio.sleep(0.2)
                    break

            # Inspect while the broker failure is still active; restoration may retry immediately.
            self.assertEqual(len(self.transport.get_committed_messages()), 0)
            self.assertFalse(any(m["type"] == "RESULT" and m.get("transport_type") == "road"
                                 for _, m in self.transport.get_sent_messages("analysis.results")))
            await self.worker.stop()

        # Проверяем:
        # 1. Ж/Д результат успешно опубликован в Kafka
        sent_messages = [m for _, m in self.transport.get_sent_messages("analysis.results")]
        rail_results = [
            m for m in sent_messages
            if m.get("type") == EventType.RESULT.value and m.get("transport_type") == "rail"
        ]
        self.assertEqual(len(rail_results), 1, "Ж/Д результат должен быть опубликован")

        # 2. Авто результат НЕ опубликован из-за сбоя сети
        road_results = [
            m for m in sent_messages
            if m.get("type") == EventType.RESULT.value and m.get("transport_type") == "road"
        ]
        self.assertEqual(len(road_results), 0, "Авто результат не должен быть опубликован из-за сбоя")

        # 3. КРИТИЧНО: Оффсет команды START НЕ закоммичен!
        committed = self.transport.get_committed_messages()
        self.assertEqual(
            len(committed),
            0,
            "Оффсет команды START НЕ должен коммититься, если публикация хотя бы одной ветки упала!",
        )

        await self.worker.stop()
        worker_task.cancel()

    async def test_publish_event_retry_success(self):
        """
        Проверяет явный повтор публикации события (retry mechanism):
        Если отправка в Kafka временно падает на первой попытке, но проходит на второй,
        событие успешно доставляется и оффсет подтверждается.
        """
        worker_task = asyncio.create_task(self.worker.start())

        start_cmd = {
            "message_id": uuid_for("msg-retry-test-001"),
            "job_id": uuid_for("job-retry-success"),
            "type": "START",
            "payload": {
                "area": {
                    "first_point": {"latitude": 59.7950, "longitude": 30.3850},
                    "second_point": {"latitude": 59.8240, "longitude": 30.4410},
                },
                "transports": ["rail"],
            },
        }

        original_send_event = self.worker.producer.send_event
        attempt_counter = {"count": 0}

        async def flaky_send_event(envelope):
            if envelope.type == EventType.RESULT.value:
                attempt_counter["count"] += 1
                if attempt_counter["count"] == 1:
                    raise ConnectionResetError("Temporary broker disconnect on attempt 1")
            return await original_send_event(envelope)

        with patch.object(self.worker.producer, "send_event", side_effect=flaky_send_event):
            await self.transport.put_test_command(
                "analysis.commands", uuid_for("job-retry-success"), start_cmd
            )

            await self._wait_for_results_and_commit(worker_task, result_count=1, timeout=4)

        self.assertGreaterEqual(attempt_counter["count"], 2, "Должен был сработать повтор отправки")
        sent_results = [
            m for _, m in self.transport.get_sent_messages("analysis.results")
            if m.get("type") == EventType.RESULT.value
        ]
        self.assertEqual(len(sent_results), 1, "Результат должен быть успешно доставлен после ретрая")
        committed = self.transport.get_committed_messages()
        self.assertEqual(len(committed), 1, "Оффсет должен быть успешно закоммичен")

        await self.worker.stop()
        worker_task.cancel()

    async def test_out_of_order_jobs_partition_leapfrog_prevention(self):
        """
        Проверяет защиту от перескакивания оффсетов между асинхронными задачами в одной партиции:
        Задача 1 (offset 1, долгая) и Задача 2 (offset 2, быстрая).
        Когда Задача 2 завершается первой, её оффсет 2 НЕ должен коммититься в Kafka, пока Задача 1 выполняется.
        Когда Задача 1 завершается, коммитится максимальный оффсет 2.
        """
        worker_task = asyncio.create_task(self.worker.start())

        start_cmd_1 = {
            "message_id": uuid_for("msg-job-slow-001"),
            "job_id": uuid_for("job-slow"),
            "type": "START",
            "payload": {
                "area": {
                    "first_point": {"latitude": 59.7950, "longitude": 30.3850},
                    "second_point": {"latitude": 59.8240, "longitude": 30.4410},
                },
                "transports": ["rail"],
            },
        }

        start_cmd_2 = {
            "message_id": uuid_for("msg-job-fast-002"),
            "job_id": uuid_for("job-fast"),
            "type": "START",
            "payload": {
                "area": {
                    "first_point": {"latitude": 59.7950, "longitude": 30.3850},
                    "second_point": {"latitude": 59.8240, "longitude": 30.4410},
                },
                "transports": ["rail"],
            },
        }

        slow_event = asyncio.Event()
        original_single_pipeline = self.worker._run_single_transport_pipeline

        async def controlled_pipeline(job_id, transport, payload, token):
            if job_id == uuid_for("job-slow"):
                await slow_event.wait()
            return await original_single_pipeline(job_id, transport, payload, token)

        with patch.object(self.worker, "_run_single_transport_pipeline", side_effect=controlled_pipeline):
            # Отправляем задачу 1 (получит offset 1)
            await self.transport.put_test_command("analysis.commands", uuid_for("job-slow"), start_cmd_1)
            # Отправляем задачу 2 (получит offset 2)
            await self.transport.put_test_command("analysis.commands", uuid_for("job-fast"), start_cmd_2)

            # Ждем завершения быстрой задачи job-fast
            for _ in range(40):
                await asyncio.sleep(0.1)
                sent_fast = [
                    m for _, m in self.transport.get_sent_messages("analysis.results")
                    if m.get("job_id") == uuid_for("job-fast") and m.get("type") == EventType.RESULT.value
                ]
                if len(sent_fast) >= 1:
                    break

            # КРИТИЧЕСКАЯ ПРОВЕРКА: job-fast завершился, но его оффсет НЕ должен быть закоммичен,
            # так как job-slow (с меньшим оффсетом) ещё выполняется в той же партиции!
            committed_so_far = self.transport.get_committed_messages()
            self.assertEqual(
                len(committed_so_far),
                0,
                "Оффсет быстрой задачи НЕ должен перепрыгивать через незавершенную медленную задачу в той же партиции!",
            )

            # Разблокируем медленную задачу
            slow_event.set()

            # Ждём и результаты, и фактический commit до offset 2.
            await self._wait_for_results_and_commit(worker_task, result_count=2, timeout=4, offset=2)

            # Теперь обе задачи завершены: оффсет должен быть закоммичен вплоть до оффсета 2
            committed_final = self.transport.get_committed_messages()
            self.assertGreaterEqual(
                len(committed_final),
                1,
                "После завершения медленной задачи непрерывный оффсет должен быть закоммичен в Kafka",
            )
            max_committed_offset = max(c.offset for c in committed_final)
            self.assertEqual(max_committed_offset, 2, "Должен быть закоммичен оффсет 2")

        await self.worker.stop()
        worker_task.cancel()
