# Транзакции

Транзакция объединяет SQL-изменения: успешный блок фиксируется, при исключении PostgreSQL откатывает блок. Отправка в Kafka и подтверждение offset выполняются **после** транзакции БД и не являются её частью.

| Операция | Данные в одной транзакции | Зачем | Где |
| --- | --- | --- | --- |
| Подготовка Python схемы | Создание ограниченной роли и схемы `worker` | Не оставить частичную настройку доступа | `db/bootstrap.py:bootstrap` |
| Python миграция | SQL файла + запись версии/хэша в `schema_migrations` | Таблица и отметка о версии появляются вместе | `db/migrate.py:migrate` |
| Приём `START` | `jobs`, `received_commands`, `job_transports` | Не оставить задачу без команды/веток | `db/worker_repository.py:accept_start` |
| Старт ветки | статус `running`, число попыток, исходящее `STATUS` | Статус и событие согласованы | `db/worker_repository.py:start_branch` |
| Завершение ветки | `completed`/`failed`, ошибка и `RESULT` в `outgoing_events` | Если событие не записалось, ветка не считается завершённой | `db/worker_repository.py:complete_branch` |
| `CANCEL` | флаг отмены, незавершённые ветки, замещение pending событий, событие отмены | Согласованная отмена | `db/worker_repository.py:accept_cancel` |
| Доставка события | смена `pending` на `sent` или запись последней ошибки | Отдельная короткая операция после попытки отправки | `db/worker_repository.py:_delivery` |
| Go: новая задача | `public.jobs` + START в `public.outbox` | Команда не существует без задачи | `internal/adapter/postgres/job.go:CreateJob` |
| Go: приём результата | `public.inbox` + статус/граф/метрики/ошибка | Дубли `message_id` не применяются второй раз | `internal/adapter/postgres/inbox.go:CreateAnalysisRes` |
| Go: чтение результата | `REPEATABLE READ`, read-only | Согласованный снимок статуса и результатов веток | `internal/adapter/postgres/job.go:GetAnalysisResult` |

Все операции Python над одной задачей используют `db/postgres_repository.py:PostgresWorkerRepository._session`: `pool.connection()`, `conn.transaction()`, `SELECT ... FOR UPDATE`. Блокировка строки задачи сериализует изменения её веток. Кэш rail OSM использует отдельное соединение с `INSERT ... ON CONFLICT DO UPDATE`; его запись не входит в транзакцию завершения задачи.

Сценарий сбоя: если `complete_branch` успел обновить `rail` на `completed`, но вставка `RESULT` нарушила уникальность `message_id`, транзакция откатит изменение статуса. Это проверяет `tests/storage_contract.py:test_result_and_branch_are_rolled_back_together` на PostgreSQL-адаптере.

После фиксации `RESULT` в Python outbox отправитель публикует его в Kafka. Ошибка отправки оставляет `pending`, фоновый цикл повторяет отправку. После подтверждения Kafka ставится `sent`; повторные сообщения допускаются, а Go inbox отсекает дубликаты по `message_id`. Это даёт восстановление после сбоя, но не делает PostgreSQL и Kafka единой атомарной транзакцией.
