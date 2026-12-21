# Развёртывание Python worker

Основная инструкция для всего стека находится в [общем разделе](../deployment.md). Скрипт `coursework/python/deploy.py` выполняет последовательность: поднять PostgreSQL/Kafka/MinIO → построить образ Python → `python -m graph_service.db bootstrap` → `python -m graph_service.db migrate` → запустить общий Compose с `backend/python/compose.worker-storage.yaml`.

`bootstrap` создаёт ограниченную роль `graph_worker` и схему `worker` в **уже существующей** базе Go. `migrate` создаёт пять прикладных таблиц из `backend/python/src/graph_service/db/migrations/0001_worker_storage.sql` и служебную `schema_migrations`. Worker сам миграции при старте не применяет: он проверяет версии и контрольные суммы в `db/runtime.py:check_schema`.

Пароль администратора берётся из корневого `.env`; пароль роли Python передаётся через `WORKER_DB_PASSWORD` в окружении. Для рабочего подключения используется `WORKER_DATABASE_DSN` и `PGPASSWORD`. Параметры пула определены в `db/connection.py`, чтение настроек — в `config.py`. PostgreSQL-кэш rail OSM активируется `OSM_CACHE_BACKEND=postgres`; TTL по умолчанию 604800 секунд.

При запуске до первого анализа таблицы `worker.jobs`, `worker.job_transports`, `worker.received_commands`, `worker.outgoing_events` и `worker.osm_cache` пусты. Они заполняются по мере поступления команд и ответов Overpass. Тестовые OSM данные лежат в `backend/python/src/graph_service/fixtures/` и используются в offline тестах, а не загружаются в рабочую БД как seed.
