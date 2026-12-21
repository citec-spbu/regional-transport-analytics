# Развёртывание и начальные данные

Требуется Docker Compose v2 и Python 3 на компьютере для скрипта. Команды выполнять из корня репозитория. Скопируйте `.env.example` в `.env` и задайте свои пароли Go PostgreSQL и MinIO. **Не публикуйте `.env`.**

```sh
cp .env.example .env
export WORKER_DB_PASSWORD='локальный-пароль-роли-graph_worker'
python3 backend/python/coursework/deploy.py
```

`deploy.py` использует существующие `compose.yaml` и `backend/python/compose.worker-storage.yaml`. Он поднимает PostgreSQL 17, Kafka и MinIO, создаёт ограниченную роль и схему `worker`, применяет Python SQL-миграции и запускает стек с `WORKER_STORAGE=postgres`, `OSM_CACHE_BACKEND=postgres`. Go при запуске применяет свои миграции Goose. Скрипт повторяемый: уже созданная роль не получает новый пароль. Если пароль роли уже существует, используйте его в `WORKER_DB_PASSWORD`.

Если нужен базовый запуск без worker PostgreSQL, существующая команда `docker compose up -d --build` использует memory режим Python; для защиты постоянного хранения используйте скрипт выше.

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

Скрипт не удаляет volumes. Для остановки без удаления данных используйте `docker compose -f compose.yaml -f backend/python/compose.worker-storage.yaml down` (понадобятся те же переменные окружения override).
