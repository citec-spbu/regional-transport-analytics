# Тесты и тестовые данные Go

Из корня репозитория `make test` делегирует запуск Go `go test -race -timeout 5m ./...` в `backend/orchestrator-service`. Для интеграционных тестов нужны Docker и Testcontainers; они поднимают временный PostgreSQL 17 и Kafka, применяют миграции и очищают контейнеры после теста.

```sh
make test
# Отдельно интеграционный пакет:
(cd backend/orchestrator-service && go test -race -timeout 5m ./test/integration)
# Полный стек из корня репозитория (отдельный Compose project):
make e2e
```

| Проверка | Где | Данные |
| --- | --- | --- |
| HTTP обработчики анализа, heartbeat, отмены и регионов | `internal/controller/http/analysis_test.go`, `regions_test.go` | Примерные запросы и mock usecase |
| Бизнес-логика задачи, отмены, heartbeat и региона | `internal/usecase/job_test.go`, `analysis_worker_test.go`, `region_test.go` | Сгенерированные UUID, GeoJSON и mock хранилища |
| Приём Kafka результата и сохранение в БД | `test/integration/analysis_res_test.go` | Временные PostgreSQL/Kafka; граф из узлов, рёбер и метрик; проверка HTTP результата, статуса и DLQ |
| Полный стек по HTTP | `test/e2e/e2e_test.go` | GeoJSON полигона и задачи; запускается только с тегом `e2e` через корневой `make e2e` |
| Демонстрационный регион при старте | `testdata/spb.geojson` | Реальный файл границ СПб для MinIO и `regions` |

В `test/integration/helpers_test.go` пример задачи создаётся с UUID региона, `road`, статусом `queued` и BBox между `(59.93, 30.32)` и `(59.94, 30.33)`. В `analysis_res_test.go` пример графа содержит склад, дорожные узлы, ребро и метрики `pagerank`/`vertex_count`. Это тестовые записи, создаваемые в отдельной контейнерной БД. Для приложения стартовый GeoJSON лежит в `backend/orchestrator-service/testdata/spb.geojson`.

`make e2e` использует отдельный Compose project и временные volumes, затем удаляет их. Unit-тесты Go можно запускать без Docker, интеграционные требуют доступного Docker daemon. В существующих интеграционных тестах проверяются сохранение результата, статус и DLQ; отдельного теста с намеренной SQL-ошибкой между `INSERT inbox` и `Commit`, аналогичного Python rollback-тесту, сейчас нет. Python тесты описаны в [соседней папке](../python/testing.md).
