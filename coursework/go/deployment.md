# Развёртывание Go orchestrator

Общий запуск с PostgreSQL worker: [инструкция проекта](../deployment.md). Go использует `DSN` из окружения; в корневом `compose.yaml` он строится из `GO_DB_USER`, `GO_DB_PASSWORD`, `GO_DB_NAME` и имени сервиса `postgres`. В `cmd/app/main.go:runApp` приложение вызывает `RunMigrations`, затем открывает `pgxpool.Pool`. Если миграции не применились, HTTP-сервис не запускается. Применённые версии хранит `goose_db_version`.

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

Начальные данные: `backend/orchestrator-service/testdata/spb.geojson`. При запуске функция `seedDemoRegion` из `cmd/app/main.go` создаёт бакет `regions`, при необходимости загружает файл в MinIO и регистрирует `spb.geojson` в PostgreSQL. Его ID виден в `GET /regions` и в логе `demo region ready`. Дополнительный SQL seed для графов не нужен: графы рассчитываются по запросу.

Для запуска Go в составе стека используйте `python3 coursework/python/deploy.py`. Отдельный базовый запуск без worker PostgreSQL: `docker compose up -d --build`. Не запускайте `make migrate-down` на данных, которые нужно сохранить: эта команда удаляет таблицы Go при откате до версии 0.
