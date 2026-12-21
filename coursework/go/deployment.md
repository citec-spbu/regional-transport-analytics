# Развёртывание Go orchestrator

Общий запуск с PostgreSQL worker: [инструкция проекта](../deployment.md). Для Go нужен Docker Compose v2 либо Go 1.27.1 при локальном запуске. Создайте корневой `.env` из `.env.example`, задайте `GO_DB_NAME`, `GO_DB_USER`, `GO_DB_PASSWORD`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`.

```sh
cp .env.example .env
export WORKER_DB_PASSWORD='локальный-пароль-роли-graph_worker'
python3 coursework/deploy.py
docker compose ps
curl http://localhost:8080/healthz
curl http://localhost:8080/regions
```

Go получает `DSN` из окружения; в корневом `compose.yaml` он строится из `GO_DB_USER`, `GO_DB_PASSWORD`, `GO_DB_NAME` и адреса контейнера `postgres:5432`. Последовательность в `backend/orchestrator-service/cmd/app/main.go:runApp`: разобрать DSN → открыть `pgxpool.Pool` → проверить соединение `Ping` → применить миграции `RunMigrations` → подготовить MinIO и демонстрационный регион → запустить HTTP/Kafka workers. Если PostgreSQL недоступен или миграции не применились, HTTP-сервис не запускается.

`RunMigrations` использует `sql.Open("pgx", dsn)` и `goose.Up`, читает SQL из `backend/orchestrator-service/migrations/` и сохраняет версии в служебной `goose_db_version`. Для рабочих запросов используется пул `pgxpool`, репозиторий — `internal/adapter/postgres`. Параметры передаются через `$1`, `$2` и т. д., SQL не собирается из пользовательских значений. Таблицы создаёт Goose, вручную выполнять `CREATE TABLE` при обычном старте не требуется.

Исходные SQL-файлы находятся в `backend/orchestrator-service/migrations/0001`–`0014`. Актуальные прикладные таблицы схемы `public`:

| Таблица | Назначение |
| --- | --- |
| `regions` | ID, имя и `object_key` границы в MinIO |
| `jobs` | задача, массив `region_ids`, виды транспорта, статус и BBox |
| `graphs` | JSONB графа на `(job_id, transport_type)` |
| `metrics` | JSONB показателей на `(job_id, transport_type)` |
| `analysis_work_outcomes` | итог/ошибка по виду транспорта |
| `outbox` | команды `START`/`CANCEL`, ожидающие отправки в Kafka |
| `inbox` | ID обработанных входящих событий от Python |

`jobs.region_ids` — массив UUID; после миграции 0013 обычного FK к `regions` у этого поля нет. Выбранные регионы проверяет код Go. Границы GeoJSON живут в MinIO, а `regions.object_key` хранит ссылку. Не путать `public.outbox` Go с `worker.outgoing_events` Python: обе таблицы обслуживают разные направления Kafka.

Начальные данные: `backend/orchestrator-service/testdata/spb.geojson`. При запуске `runApp` создаёт бакет `regions`; затем `seedDemoRegion` при необходимости загружает файл в MinIO и регистрирует `spb.geojson` в PostgreSQL. Его ID виден в `GET /regions` и в логе `demo region ready`. Дополнительный SQL seed для графов не нужен: графы рассчитываются по запросу.

Go и Python работают с одной PostgreSQL базой, но владеют разными схемами. После старта `public.regions` содержит демонстрационный регион, а `jobs`, `graphs`, `metrics`, `analysis_work_outcomes`, `outbox`, `inbox` заполняются при запросах пользователя и обмене с Kafka. Python таблицы `worker.*` подготавливаются отдельными командами `bootstrap`/`migrate` в общем скрипте.

Для базового запуска с Python в memory режиме доступна команда `docker compose up -d --build`. Команды `make migrate-status` и `make migrate-up` в `backend/orchestrator-service` управляют Go миграциями отдельно. Не запускайте `make migrate-down` на данных, которые нужно сохранить: откат до версии 0 удаляет таблицы Go.
