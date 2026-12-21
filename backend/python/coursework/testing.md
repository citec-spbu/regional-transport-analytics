# Тесты и тестовые данные

Основная команда из `backend/python` после установки `requirements.txt`: `pytest tests/ -q`. В CI выполняется `pytest tests/ -v` (`.github/workflows/backend-python.yml`). Без `WORKER_TEST_DATABASE_DSN` проверки **на настоящем PostgreSQL пропускаются**; обычный зелёный CI не подтверждает их выполнение.

| Проверка | Файл | Тестовые данные |
| --- | --- | --- |
| Приём команды, повторы, отмена, статус веток, откат `RESULT` | `tests/storage_contract.py`; запускается для memory и PostgreSQL адаптеров | `start()` создаёт UUID, область `(1,2)`–`(3,4)`, `road` и `rail`; `result()` — пустой граф и метрики |
| Миграции и SQL ограничения | `tests/integration/test_storage_migrations.py` | Временная миграция с `SELECT 1 / 0`; неверные FK, `sea`, неверный JSON |
| Реальная БД: конкурентные дубликаты, откат даже при autocommit | `tests/integration/test_worker_storage_postgres.py` | 8 повторов одной START команды, намеренная коллизия `message_id` |
| Рестарт worker, сохранение событий, повторная отправка | `tests/integration/test_worker_postgres_runtime.py` | Искусственные сбои до/после записи и отправки |
| Кэш rail OSM, TTL, повторное использование между задачами | `tests/integration/test_rail_cache_postgres.py`, `tests/rail_cache_contract.py` | Небольшие JSON ответы с `way` и `station`, искусственное истечение TTL |
| Полный offline анализ и сообщения Kafka | `tests/integration/test_worker_e2e_offline.py`, `test_worker_multi_transport_e2e.py` | Локальные OSM фикстуры, Кронштадт `[59.9700,29.7000,60.0300,29.8500]`, `MockKafkaTransport` |
| Go HTTP/хранилище | `backend/orchestrator-service/internal/**/*_test.go`, `backend/orchestrator-service/test/e2e` | `backend/orchestrator-service/testdata/spb.geojson` и тестовые объекты Go |

Для PostgreSQL тестов нужна **отдельная disposable база**, чьё фактическое имя начинается с `rta_worker_test_`, и `WORKER_TEST_DATABASE_DSN` к ней. Fixtures удаляют и создают схему `worker`; не направляйте их на рабочую БД. Тест bootstrap роли требует административных полномочий в этой изолированной базе.

```sh
export WORKER_TEST_DATABASE_DSN='host=localhost port=5432 dbname=rta_worker_test_course user=postgres'
export PGPASSWORD='локальный-пароль-тестовой-базы'
cd backend/python
pytest tests/integration/test_storage_migrations.py tests/integration/test_worker_storage_postgres.py tests/integration/test_worker_postgres_runtime.py tests/integration/test_rail_cache_postgres.py -q
```

Файл `backend/orchestrator-service/testdata/spb.geojson` автоматически загружается в MinIO/`public.regions` при первом запуске Go. Python `src/graph_service/fixtures/` содержит offline OSM ответы/GraphML и позволяет проверять анализ без Overpass. Это разные виды тестовых данных: регион для приложения и исходные графовые данные для тестов.
