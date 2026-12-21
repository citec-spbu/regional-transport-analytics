# Развёртывание и начальные данные

Требуется Docker Compose v2. Команды выполнять из корня репозитория. Скопируйте `.env.example` в `.env` и задайте свои `GO_DB_PASSWORD`, `WORKER_DB_PASSWORD` и `S3_SECRET_KEY`. **Не публикуйте `.env`.**

```sh
cp .env.example .env
docker compose up -d --build
```

Единственный корневой `compose.yaml` поднимает PostgreSQL 17, Kafka, MinIO, Go, Python и frontend. Одноразовый сервис `worker-db-init` после готовности PostgreSQL создаёт ограниченную роль и схему `worker`, затем применяет Python SQL-миграции. `graph-service` запускается после успешного завершения этого шага с `WORKER_STORAGE=postgres` и `OSM_CACHE_BACKEND=postgres`. Go при запуске применяет свои миграции Goose. Если роль уже существует, bootstrap не меняет её пароль; в `.env` должен остаться действующий `WORKER_DB_PASSWORD`.

`coursework/deploy.py` — необязательная обёртка над этой же командой, если нужен запуск с ожиданием готовности сервисов. Для работы обёртки нужен Python 3 на компьютере.

## Структура и инициализация

- Go миграции: `backend/orchestrator-service/migrations/0001`–`0014`, схема `public`: `regions`, `jobs`, `graphs`, `metrics`, `analysis_work_outcomes`, `outbox`, `inbox`.
- Python миграция: `backend/python/src/graph_service/db/migrations/0001_worker_storage.sql`, схема `worker`: `jobs`, `job_transports`, `received_commands`, `outgoing_events`, `osm_cache`; мигратор добавляет `schema_migrations`.
- MinIO: бакет `regions`, GeoJSON границ; PostgreSQL `regions.object_key` хранит ключ объекта.
- Kafka: `analysis.commands`, `analysis.results`, `analysis.results.dlq` создаёт `kafka-init`.
- При первом старте Go загружает пример `backend/orchestrator-service/testdata/spb.geojson` в MinIO и регистрирует `spb.geojson` в `regions`. Его `region_id` выводится в логе `demo region ready` и доступен через `GET /regions`.
- OSM-графы/кэш не заполняются SQL seed: данные подгружаются при анализе области; для тестов есть локальные фикстуры в `backend/python/src/graph_service/fixtures/`.

Проверка после запуска:

```sh
docker compose ps
curl http://localhost:8080/healthz
curl http://localhost:8080/regions
```

Интерфейс: <http://localhost:5173>. Для проверки миграций Python можно запустить `python -m graph_service.db check` внутри `graph-service` с настроенным `WORKER_DATABASE_DSN`; полный контроль версий при старте делает `db/runtime.py:check_schema`.

Для остановки без удаления данных используйте `docker compose down`. Не добавляйте `--volumes`, если данные нужно сохранить.
