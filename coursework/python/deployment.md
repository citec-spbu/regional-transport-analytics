# Развёртывание Python worker

Основная инструкция для всего стека находится в [общем разделе](../deployment.md). Корневой `compose.yaml` выполняет последовательность: поднять PostgreSQL → запустить одноразовый `worker-db-init` (`python -m graph_service.db bootstrap`, затем `migrate`) → запустить `graph-service` с PostgreSQL-хранилищем. Параллельно запускаются Kafka, MinIO, Go и frontend.

`bootstrap` создаёт ограниченную роль `graph_worker` и схему `worker` в **уже существующей** базе Go. `migrate` создаёт пять прикладных таблиц из `backend/python/src/graph_service/db/migrations/0001_worker_storage.sql` и служебную `schema_migrations`. Worker сам миграции при старте не применяет: он проверяет версии и контрольные суммы в `db/runtime.py:check_schema`.

Пароль администратора и пароль роли Python берутся из корневого `.env` (`GO_DB_PASSWORD` и `WORKER_DB_PASSWORD`). Compose передаёт `WORKER_DATABASE_DSN` и `PGPASSWORD` в worker. Параметры пула определены в `db/connection.py`, чтение настроек — в `config.py`. PostgreSQL-кэш rail OSM включён в Compose; TTL по умолчанию 604800 секунд.

При запуске до первого анализа таблицы `worker.jobs`, `worker.job_transports`, `worker.received_commands`, `worker.outgoing_events` и `worker.osm_cache` пусты. Они заполняются по мере поступления команд и ответов Overpass. Тестовые OSM данные лежат в `backend/python/src/graph_service/fixtures/` и используются в offline тестах, а не загружаются в рабочую БД как seed.
