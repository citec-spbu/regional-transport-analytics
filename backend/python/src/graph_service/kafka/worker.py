import sys
import asyncio
from typing import Dict, Any, Optional

from graph_service.domain.models import (
    AnalysisRequest,
    AnalysisResponse,
    AnalysisStatus,
    TerritoryBounds,
    TerritorySourceType,
    FacilitySourceType,
    TransportMode,
)
from graph_service.domain.errors import (
    GraphServiceError,
    TerritoryValidationError,
    UnsupportedTransportError,
    OSMUnavailableError,
    GraphBuildError,
    MetricsCalculationError,
)
from graph_service.application.build_graph import TerritoryAnalysisService
from graph_service.application.cancellation import CancellationToken, TaskCancelledException
from graph_service.db.repository import JobRepository
from graph_service.db.memory_repository import MemoryJobRepository
from graph_service.kafka.schemas import (
    KafkaEnvelope,
    CommandType,
    EventType,
    TaskStatus,
    ErrorCode,
    StartCommandPayload,
    StatusEventPayload,
    ResultEventPayload,
    ErrorPayload,
)
from graph_service.kafka.consumer import CommandConsumer
from graph_service.kafka.producer import EventProducer
from graph_service.kafka.transport import KafkaTransportInterface
from graph_service.kafka.offset_tracker import PartitionOffsetTracker


class AnalysisWorker:
    """
    Основной оркестратор фонового воркера Kafka.
    Слушает входящие команды (START, CANCEL) и публикует события (STATUS, RESULT).
    """

    def __init__(
        self,
        transport: KafkaTransportInterface,
        repository: Optional[JobRepository] = None,
        analysis_service: Optional[TerritoryAnalysisService] = None,
    ):
        self.transport = transport
        self.repository = repository or MemoryJobRepository()
        self.analysis_service = analysis_service or TerritoryAnalysisService()
        self.offset_tracker = PartitionOffsetTracker()
        self.consumer = CommandConsumer(transport=self.transport, offset_tracker=self.offset_tracker)
        self.producer = EventProducer(transport=self.transport)

        # Активные задачи в процессе вычисления (job_id -> CancellationToken)
        self._active_tokens: Dict[str, CancellationToken] = {}
        self._active_tasks: Dict[str, asyncio.Task] = {}
        self._running = False

    async def start(self) -> None:
        """
        Запускает транспорт и цикл обработки команд Kafka.
        """
        self._running = True
        await self.transport.start()
        print("[*] Kafka AnalysisWorker запущен и ожидает входящие команды...")
        await self.consumer.start(self.handle_command)

    async def stop(self) -> None:
        """
        Останавливает воркер и все выполняющиеся фоновые вычисления.
        """
        self._running = False
        # Отменяем все активные вычисления
        for job_id, token in list(self._active_tokens.items()):
            token.cancel()

        await self.consumer.stop()
        await self.transport.stop()
        print("[*] Kafka AnalysisWorker остановлен.")

    async def _commit_offset(self, ctx: Optional[Any]) -> None:
        """
        Подтверждает оффсет сообщения через PartitionOffsetTracker,
        гарантируя, что оффсеты в одной партиции коммитятся строго монотонно
        и не перескакивают через необработанные или упавшие сообщения.
        """
        if ctx is None:
            return
        committable_ctx = await self.offset_tracker.mark_completed(ctx)
        if committable_ctx is not None:
            await self.transport.commit(committable_ctx)

    async def _mark_offset_failed(self, ctx: Optional[Any]) -> None:
        """
        Фиксирует сбой обработки сообщения в PartitionOffsetTracker,
        блокируя коммит последующих оффсетов по данной партиции.
        """
        if ctx is None:
            return
        await self.offset_tracker.mark_failed(ctx)

    async def _send_event_with_retry(
        self,
        envelope: KafkaEnvelope,
        max_retries: int = 3,
        initial_delay_sec: float = 0.5,
        backoff_factor: float = 2.0,
    ) -> None:
        """
        Отправляет событие в Kafka с автоматическим повтором при временных сбоях сети/брокера.
        """
        delay = initial_delay_sec
        last_exception = None

        for attempt in range(1, max_retries + 1):
            try:
                await self.producer.send_event(envelope)
                return
            except Exception as err:
                last_exception = err
                print(
                    f"[!] Сбой отправки события {envelope.type} ({envelope.transport_type or 'all'}) "
                    f"в Kafka (попытка {attempt}/{max_retries}): {err}",
                    file=sys.stderr,
                )
                if attempt < max_retries:
                    await asyncio.sleep(delay)
                    delay *= backoff_factor

        print(
            f"[-] Не удалось отправить событие {envelope.type} ({envelope.transport_type or 'all'}) "
            f"в Kafka после {max_retries} попыток: {last_exception}",
            file=sys.stderr,
        )
        raise last_exception

    async def handle_command(self, envelope: KafkaEnvelope, ctx: Optional[Any] = None) -> None:
        """
        Маршрутизирует входящую команду (START или CANCEL) с сохранением контекста оффсета.
        """
        cmd_type = envelope.type.upper()

        if cmd_type == CommandType.START.value:
            await self._handle_start(envelope, ctx)
        elif cmd_type == CommandType.CANCEL.value:
            await self._handle_cancel(envelope, ctx)
        else:
            print(f"[!] Получена неизвестная команда: '{cmd_type}' для задачи {envelope.job_id}")
            if ctx is not None:
                await self._commit_offset(ctx)

    async def _handle_start(self, envelope: KafkaEnvelope, ctx: Optional[Any] = None) -> None:
        """
        Обрабатывает команду запуска анализа START.
        - Идемпотентность: повторная отправка готового результата или продолжение расчета.
        - Устойчивость: сбой отправки running не оставляет задачу без вычисления (Issue 2).
        - Ручной коммит оффсета строго после отправки результата (Issue 1).
        """
        job_id = envelope.job_id
        message_id = envelope.message_id

        # 1. Проверка идемпотентности сообщения
        if self.repository.is_message_processed(message_id):
            if job_id in self._active_tokens:
                print(f"[*] Задача {job_id} уже выполняется в данный момент. Пропускаем дубликат.")
                if ctx is not None:
                    await self._commit_offset(ctx)
                return

            saved_result = self.repository.get_saved_result(job_id)
            if saved_result:
                print(f"[*] Сообщение {message_id} уже обработано ранее. Повторная отправка сохраненного результата.")
                res_envelope = KafkaEnvelope.from_dict(saved_result)
                await self._send_event_with_retry(res_envelope)
                if ctx is not None:
                    await self._commit_offset(ctx)
                return

            print(f"[!] Сообщение {message_id} было получено ранее, но результат не был сохранен. Повторяем вычисления.")

        # 2. Проверка, не выполняется ли уже эта задача
        if job_id in self._active_tokens:
            print(f"[!] Задача {job_id} уже выполняется. Повторный запуск проигнорирован.")
            if ctx is not None:
                await self._commit_offset(ctx)
            return

        # 3. Валидация входных данных команды START
        try:
            start_payload = StartCommandPayload.from_dict(envelope.payload)
        except ValueError as val_err:
            self.repository.mark_message_processed(message_id, job_id)
            await self._emit_failed_result(
                job_id=job_id,
                code=ErrorCode.INVALID_PARAMETERS.value,
                message=str(val_err),
            )
            if ctx is not None:
                await self._commit_offset(ctx)
            return

        initial_transport = start_payload.get_transport_type()

        try:
            start_payload.validate_transports()
        except ValueError as trans_err:
            self.repository.mark_message_processed(message_id, job_id)
            await self._emit_failed_result(
                job_id=job_id,
                code=ErrorCode.UNSUPPORTED_TRANSPORT.value,
                message=str(trans_err),
                transport_type=initial_transport,
            )
            if ctx is not None:
                await self._commit_offset(ctx)
            return

        # 4. Регистрация токена отмены и фиксация message_id
        token = CancellationToken()
        self._active_tokens[job_id] = token
        self.repository.mark_message_processed(message_id, job_id)

        # 5. Отправка промежуточного статуса running для каждого запрошенного вида транспорта.
        for t in start_payload.transports:
            try:
                await self._emit_status(
                    job_id=job_id,
                    status=TaskStatus.RUNNING.value,
                    transport_type=t,
                )
                self.repository.save_job_state(
                    job_id,
                    status=TaskStatus.RUNNING.value,
                    transport_type=t,
                )
            except Exception as status_err:
                print(f"[!] Предупреждение: не удалось отправить статус RUNNING для {job_id} ({t}): {status_err}")

        # 6. Запуск вычислений в фоновом режиме с передачей ctx для Manual Commit после завершения (Issue 1)
        task = asyncio.create_task(
            self._run_analysis_pipeline(
                job_id=job_id,
                payload=start_payload,
                token=token,
                ctx=ctx,
            )
        )
        self._active_tasks[job_id] = task

    async def _handle_cancel(self, envelope: KafkaEnvelope, ctx: Optional[Any] = None) -> None:
        """
        Обрабатывает команду отмены вычислений CANCEL.
        Если задача ещё выполняется — посылает сигнал отмены в токен.
        Если задача уже завершилась или не активна — переводит её в canceled и подтверждает событием,
        чтобы в Go-оркестраторе не зависал статус cancel_requested.
        """
        job_id = envelope.job_id
        print(f"[*] Получен запрос на отмену (CANCEL) для задачи {job_id}")

        if job_id in self._active_tokens:
            # Задача выполняется — посылаем сигнал отмены
            token = self._active_tokens[job_id]
            token.cancel()
            print(f"[+] Сигнал отмены передан в вычислительный процесс задачи {job_id}")
        else:
            # Задача уже не выполняется в памяти (завершена ранее или еще не стартовала)
            state = self.repository.get_job_state(job_id)
            prev_status = state.get("status") if state else None
            known_transports = list((state.get("transports") or {}).keys()) if state else []
            if envelope.transport_type:
                transports_to_cancel = [envelope.transport_type]
            elif known_transports:
                transports_to_cancel = known_transports
            else:
                transports_to_cancel = [state.get("transport_type") or "road"] if state else ["road"]

            print(
                f"[*] Задача {job_id} не активна в памяти (статус: '{prev_status}'). "
                f"Применяем отмену по запросу Go-сервиса для транспортов: {transports_to_cancel}."
            )
            for t in transports_to_cancel:
                await self._emit_status(
                    job_id=job_id,
                    status=TaskStatus.CANCELED.value,
                    transport_type=t,
                )
                self.repository.save_job_state(
                    job_id=job_id,
                    status=TaskStatus.CANCELED.value,
                    transport_type=t,
                )

        # Команда отмены обработана — подтверждаем её оффсет
        if ctx is not None:
            await self._commit_offset(ctx)

    async def _run_single_transport_pipeline(
        self,
        job_id: str,
        transport: str,
        payload: StartCommandPayload,
        token: CancellationToken,
    ) -> None:
        """
        Выполняет построение графа и расчет метрик для одного конкретного вида транспорта ('road' или 'rail').
        Сразу по завершении публикует RESULT для этого транспорта, не дожидаясь остальных.
        """
        west, south, east, north = payload.area.to_bounds()
        bbox = TerritoryBounds(
            min_lat=south,
            min_lon=west,
            max_lat=north,
            max_lon=east,
        )

        try:
            if token.is_cancelled:
                raise TaskCancelledException(f"Построение графа {transport} отменено")

            from graph_service.application.graph_serializer import GraphSerializer
            from graph_service.application.metrics_service import GraphMetricsService
            from graph_service.application.rail_metrics_service import RailMetricsService

            transport_mode = TransportMode.RAIL.value if transport == "rail" else TransportMode.ROAD.value
            request = AnalysisRequest(
                territory_type=TerritorySourceType.BBOX.value,
                bbox=bbox,
                facilities=payload.facilities or [],
                facility_source=FacilitySourceType.HYBRID.value if payload.facilities else FacilitySourceType.OSM.value,
                osm_facilities_limit=100,
                knn=None,
                transport_mode=transport_mode,
                save_artifacts=True,
                include_geojson_payload=False,
                refetch=False,
            )

            # Выполняем синхронное построение графа в отдельном пуле потоков
            response: AnalysisResponse = await asyncio.to_thread(
                self.analysis_service.run_analysis,
                request,
                token,
            )

            if token.is_cancelled:
                raise TaskCancelledException(f"Построение графа {transport} отменено")

            if response.status == AnalysisStatus.ERROR.value:
                err_msg = response.error_message or f"Ошибка построения графа {transport}"
                code = ErrorCode.GRAPH_BUILD_FAILED.value
                if "Overpass" in err_msg or "зеркал" in err_msg or "OSM" in err_msg or "оффлайн" in err_msg.lower():
                    code = ErrorCode.OSM_UNAVAILABLE.value
                elif "валидации" in err_msg:
                    code = ErrorCode.INVALID_PARAMETERS.value

                await self._emit_failed_result(
                    job_id=job_id,
                    code=code,
                    message=err_msg,
                    transport_type=transport,
                )
                return transport

            log_graph = response.graph_object
            if log_graph is None:
                alias = bbox.cache_key()
                try:
                    log_graph = self.analysis_service.logistics_service.load_graphml(filename=f"{alias}_route_roads")
                except Exception:
                    log_graph = self.analysis_service.logistics_service.load_graphml(filename=f"{alias}_logistics")

            rail_facs = (
                (getattr(response, "facilities", None) or log_graph.graph.get("facilities", []))
                if transport == "rail"
                else None
            )
            graph_payload = GraphSerializer.serialize(log_graph, facilities=rail_facs)

            try:
                if transport == "rail":
                    physical_g = (
                        getattr(response, "physical_graph", None)
                        or log_graph.graph.get("physical_graph")
                        or log_graph
                    )
                    metrics = RailMetricsService.calculate_metrics(
                        graph=physical_g,
                        facilities=rail_facs,
                        routing_graph=log_graph if log_graph.is_directed() else None,
                    )
                else:
                    routes_data = getattr(response, "routes", None)
                    metrics = GraphMetricsService.calculate_metrics(log_graph, routes=routes_data)

                result_payload = ResultEventPayload(
                    status=TaskStatus.COMPLETED.value,
                    graph=graph_payload,
                    metrics=metrics,
                )
            except Exception as metrics_err:
                print(f"[-] Сбой расчёта метрик ({transport}) для задачи {job_id}: {metrics_err}")
                result_payload = ResultEventPayload(
                    status=TaskStatus.FAILED.value,
                    graph=graph_payload,
                    metrics=[],
                    error=ErrorPayload(
                        code=ErrorCode.METRICS_CALCULATION_FAILED.value,
                        message=f"Не удалось рассчитать метрики ({transport}): {metrics_err}",
                    ),
                )

            result_envelope = KafkaEnvelope.create(
                job_id=job_id,
                msg_type=EventType.RESULT.value,
                payload=result_payload.to_dict(),
                transport_type=transport,
            )
            await self._send_event_with_retry(result_envelope)
            self.repository.save_job_state(
                job_id=job_id,
                status=result_payload.status,
                result_envelope=result_envelope.to_dict(),
                transport_type=transport,
            )
            print(f"[+] Задача {job_id} ({transport}): отправлен RESULT со статусом {result_payload.status}.")
            return transport

        except TaskCancelledException:
            print(f"[*] Вычисление {transport} для задачи {job_id} остановлено по отмене.")
            await self._emit_status(
                job_id=job_id,
                status=TaskStatus.CANCELED.value,
                transport_type=transport,
            )
            self.repository.save_job_state(
                job_id=job_id,
                status=TaskStatus.CANCELED.value,
                transport_type=transport,
            )
            return transport

        except Exception as unhandled_err:
            print(f"[-] Непредвиденная ошибка в подзадаче {transport} для {job_id}: {unhandled_err}", file=sys.stderr)
            await self._emit_failed_result(
                job_id=job_id,
                code=ErrorCode.INTERNAL_ERROR.value,
                message=f"Внутренняя ошибка сервиса ({transport}): {unhandled_err}",
                transport_type=transport,
            )
            return transport

    async def _run_analysis_pipeline(
        self,
        job_id: str,
        payload: StartCommandPayload,
        token: CancellationToken,
        ctx: Optional[Any] = None,
    ) -> None:
        """
        Координирует параллельный запуск анализа по каждому запрошенному виду транспорта.
        Результат каждого транспорта отправляется мгновенно по мере готовности в отдельном RESULT.
        Оффсет сообщения START коммитится строго после успешной публикации результата КАЖДОЙ ветки.
        Если отправка в Kafka упала (в gather вернулось Exception), оффсет НЕ коммитится,
        чтобы Go-оркестратор не зависал и Kafka могла повторно доставить команду.
        """
        try:
            tasks = [
                asyncio.create_task(
                    self._run_single_transport_pipeline(
                        job_id=job_id,
                        transport=t,
                        payload=payload,
                        token=token,
                    )
                )
                for t in payload.transports
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            # 1. Проверяем результаты выполнения веток на наличие исключений (сбой публикации в Kafka)
            errors = [r for r in results if isinstance(r, Exception)]
            if errors:
                print(
                    f"[-] Ошибка публикации результата для задачи {job_id}: {errors[0]}. "
                    f"Оффсет START НЕ коммитится для предотвращения зависания Go-оркестратора.",
                    file=sys.stderr,
                )
                if ctx is not None:
                    await self._mark_offset_failed(ctx)
                raise errors[0]

            # 2. Убеждаемся, что абсолютно каждая запрошенная ветка успешно опубликовала результат
            published_transports = {r for r in results if isinstance(r, str)}
            missing_transports = set(payload.transports) - published_transports
            if missing_transports:
                err_msg = f"Не все ветки опубликовали результаты для {job_id}: пропущены {missing_transports}"
                print(f"[-] {err_msg}", file=sys.stderr)
                if ctx is not None:
                    await self._mark_offset_failed(ctx)
                raise RuntimeError(err_msg)

            # 3. Manual Commit оффсета только после успешной публикации результата КАЖДОЙ ветки
            if ctx is not None:
                await self._commit_offset(ctx)

        finally:
            self._active_tokens.pop(job_id, None)
            self._active_tasks.pop(job_id, None)

    async def _emit_status(
        self,
        job_id: str,
        status: str,
        transport_type: Optional[str] = None,
    ) -> None:
        """
        Отправляет событие STATUS в топик analysis.results.
        """
        payload = StatusEventPayload(status=status).to_dict()
        envelope = KafkaEnvelope.create(
            job_id=job_id,
            msg_type=EventType.STATUS.value,
            payload=payload,
            transport_type=transport_type,
        )
        if status == TaskStatus.CANCELED.value:
            await self._send_event_with_retry(envelope)
        else:
            await self.producer.send_event(envelope)

    async def _emit_failed_result(
        self,
        job_id: str,
        code: str,
        message: str,
        transport_type: Optional[str] = None,
    ) -> None:
        """
        Отправляет событие RESULT failed в топик analysis.results с retry.
        """
        payload = ResultEventPayload(
            status=TaskStatus.FAILED.value,
            graph=None,
            metrics=[],
            error=ErrorPayload(code=code, message=message),
        ).to_dict()
        envelope = KafkaEnvelope.create(
            job_id=job_id,
            msg_type=EventType.RESULT.value,
            payload=payload,
            transport_type=transport_type,
        )
        await self._send_event_with_retry(envelope)
        self.repository.save_job_state(
            job_id=job_id,
            status=TaskStatus.FAILED.value,
            result_envelope=envelope.to_dict(),
            error=message,
            transport_type=transport_type,
        )


async def run_worker_async(mock_kafka: bool = False):
    """
    Запускает фоновый воркер Kafka с корректной обработкой сигналов завершения ОС (SIGINT/SIGTERM).
    """
    import signal
    from graph_service.config import config
    from graph_service.kafka.transport import AioKafkaTransport, MockKafkaTransport

    print("=" * 65)
    print("PYTHON GRAPH SERVICE — KAFKA ANALYSIS WORKER (Спринт 3)")
    print("=" * 65)

    if mock_kafka:
        print("[*] Режим: MockKafkaTransport (in-memory, без подключения к брокеру)")
        transport = MockKafkaTransport()
    else:
        print(f"[*] Режим: AioKafkaTransport (подключение к брокеру: {config.kafka.bootstrap_servers})")
        print(f"[*] Входящий топик: {config.kafka.commands_topic}")
        print(f"[*] Исходящий топик: {config.kafka.results_topic}")
        print(f"[*] Consumer Group: {config.kafka.group_id}")
        transport = AioKafkaTransport(
            bootstrap_servers=config.kafka.bootstrap_servers,
            group_id=config.kafka.group_id,
            commands_topic=config.kafka.commands_topic,
        )

    repository = MemoryJobRepository()
    worker = AnalysisWorker(transport=transport, repository=repository)

    # Graceful shutdown handler
    stop_event = asyncio.Event()

    def signal_handler():
        print("\n[!] Получен сигнал завершения (SIGINT/SIGTERM). Выполняем корректную остановку воркера...")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, signal_handler)
        except NotImplementedError:
            pass

    stop_wait_task = asyncio.create_task(stop_event.wait())
    worker_task = asyncio.create_task(worker.start())

    try:
        done, pending = await asyncio.wait(
            [stop_wait_task, worker_task],
            return_when=asyncio.FIRST_COMPLETED,
        )

        for t in pending:
            t.cancel()

        if worker_task in done:
            exc = worker_task.exception()
            if exc:
                print(f"[-] Фатальная ошибка в работе воркера: {exc}", file=sys.stderr)
                await worker.stop()
                raise exc
            elif not stop_event.is_set():
                print("[-] Воркер неожиданно завершил работу без сигнала остановки.", file=sys.stderr)
                await worker.stop()
                raise RuntimeError("Воркер неожиданно завершил работу")

        # Штатная остановка по сигналу stop_event (SIGINT/SIGTERM)
        print("[*] Остановка AnalysisWorker и отмена активных задач...")
        await worker.stop()
        print("[+] Воркер успешно остановлен.")

    except (asyncio.CancelledError, KeyboardInterrupt):
        print("[*] Прерывание процесса воркера...")
        await worker.stop()
        raise


def run_worker_cli():
    """
    Синхронная точка входа для запуска воркера из CLI или __main__.py.
    """
    import argparse
    parser = argparse.ArgumentParser(description="Python Graph Service - Kafka Analysis Worker")
    parser.add_argument(
        "--mock-kafka",
        action="store_true",
        help="Запустить воркер с in-memory MockKafkaTransport (для оффлайн тестирования)",
    )
    args = parser.parse_args()

    try:
        asyncio.run(run_worker_async(mock_kafka=args.mock_kafka))
    except KeyboardInterrupt:
        print("\n[+] Процесс завершен пользователем.")
        sys.exit(0)
    except Exception as err:
        print(f"\n[-] Аварийное завершение процесса: {err}", file=sys.stderr)
        sys.exit(1)
