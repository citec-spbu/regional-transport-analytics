# Транзакции Go orchestrator

Транзакция объединяет SQL-операции: `Commit` фиксирует изменения, ошибка до `Commit` приводит к `Rollback`. Отправка в Kafka и подтверждение offset выполняются отдельно от транзакции PostgreSQL.

| Операция | Данные в одной транзакции | Зачем | Где |
| --- | --- | --- | --- |
| Создание задачи | строка `jobs` и команда `START` в `outbox` | Не оставить задачу без команды | `internal/adapter/postgres/job.go:CreateJob` |
| Запрос отмены | блокировка задачи `FOR UPDATE`, статус `cancel_requested` и команда `CANCEL` в `outbox` | Не оставить статус отмены без команды | `internal/adapter/postgres/job.go:RequestJobCancellation` |
| Приём события Python | `inbox.id` и обновления `jobs`, `graphs`, `metrics`, `analysis_work_outcomes` | Дедупликация и результат сохраняются вместе | `internal/adapter/postgres/inbox.go:CreateAnalysisRes` |
| Чтение результата | `jobs` и данные веток на одном снимке `REPEATABLE READ`, read-only | Статус и результаты читаются согласованно | `internal/adapter/postgres/job.go:GetAnalysisResult` |

В этих функциях используются `Begin`/`BeginTx`, отложенный `Rollback` и `Commit` после успешных SQL-операций. `CreateAnalysisRes` сначала вставляет ID сообщения `ON CONFLICT DO NOTHING`. Если ID уже был, повтор не меняет результат. При ошибке до `Commit` откатываются и inbox-запись, и изменения результата. Например, если сохранение графа завершилось ошибкой после вставки `inbox.id`, откат освобождает этот ID для повторной обработки сообщения.

Отправка команды в Kafka происходит **после** фиксации `jobs + outbox`. После подтверждения Kafka `outbox.status_message` меняется с `PENDING` на `READY` отдельным запросом (`internal/adapter/postgres/outbox.go:SetReadyOutboxMessage`). Входящий Kafka offset подтверждается после сохранения события в БД. Kafka и PostgreSQL не образуют одну распределённую транзакцию; устойчивость обеспечивают outbox, inbox и повторы с тем же message ID.

Миграции Go запускает `cmd/app/main.go:RunMigrations` через Goose; Goose ведёт таблицу `goose_db_version`. Миграции Python выполняются отдельно и имеют собственную таблицу `worker.schema_migrations`. При ошибке Go миграции запуск API прерывается.

При показе преподавателю: `job.go:CreateJob` — `Begin` → `INSERT jobs` → `insertOutboxCommand` → `Commit`; `inbox.go:CreateAnalysisRes` — `Begin` → `INSERT inbox` → `applyAnalysisMessage` → `Commit`. Это два коротких и понятных примера.
