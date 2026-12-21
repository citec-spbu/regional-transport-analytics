# Тесты и тестовые данные Go

Из корня репозитория `make test` делегирует запуск Go `go test -race -timeout 5m ./...` в `backend/orchestrator-service`. Для интеграционных тестов нужны Docker и Testcontainers; они поднимают временный PostgreSQL 17 и Kafka, применяют миграции и очищают контейнеры после теста.

| Проверка | Где | Данные |
| --- | --- | --- |
| HTTP обработчики анализа и регионов | `internal/controller/http/analysis_test.go`, `regions_test.go` | Примерные запросы и mock usecase |
| Бизнес-логика задачи, отмены и региона | `internal/usecase/job_test.go`, `region_test.go` | Сгенерированные UUID, GeoJSON и mock хранилища |
| Приём Kafka результата и сохранение в БД | `test/integration/analysis_res_test.go` | Временные PostgreSQL/Kafka; граф из узлов, рёбер и метрик; проверка HTTP результата и DLQ |
| Полный стек по HTTP | `test/e2e/e2e_test.go` | GeoJSON полигона и задачи; запускается только с тегом `e2e` через корневой `make e2e` |
| Демонстрационный регион при старте | `testdata/spb.geojson` | Реальный файл границ СПб для MinIO и `regions` |

`make e2e` использует отдельный Compose project и временные volumes, затем удаляет их; на общем рабочем окружении сначала проверьте параметры команды. Базовые unit-тесты Go можно запускать без Docker, но интеграционные тесты требуют доступного Docker daemon. Python тесты описаны отдельно в [соседней папке](../python/testing.md).
