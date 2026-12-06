# PostgreSQL для Python-сервиса

## Что реализовано на этом этапе

Подготовка схемы `worker`, SQL-миграции, пул соединений, команды проверки подключения
и транзакционные репозитории задач, событий и OSM-кэша.

**Kafka-воркер подключён к новым репозиториям.** По умолчанию используется новая
реализация в памяти; `WORKER_STORAGE=postgres` включает PostgreSQL. Отправка событий
идёт через сохранённую очередь. PostgreSQL-репозиторий OSM-кэша пока не используется
алгоритмами: его подключение к rail-пайплайну выполняется отдельным этапом.

Все команды ниже выполняются из `backend/python`. Существующие таблицы Go и его миграции не меняются.

## 1. Установить зависимости

При уже созданном окружении:

```sh
source venv/bin/activate
python -m pip install -r requirements.txt
export PYTHONPATH="$PWD/src"
```

Команды БД также доступны после установки пакета через `python -m pip install -e .`. SQL-файлы включены в пакет и не зависят от текущего рабочего каталога.

## 2. Запустить отдельную БД через Docker

Для разработки Python предусмотрен `compose.postgres.yaml`. Он использует PostgreSQL 17, отдельный volume и порт `55432`, чтобы не конфликтовать с основным стеком.

Задайте собственные локальные пароли вместо примеров. Не сохраняйте реальные пароли в отслеживаемых файлах и не передавайте их в командных аргументах. Значения окружения ниже — примеры для локального запуска:

```sh
export WORKER_POSTGRES_ADMIN_PASSWORD='replace-with-local-admin-password'
export WORKER_DB_PASSWORD='replace-with-different-worker-password'
docker compose -f compose.postgres.yaml up -d --wait
```

Этот Compose не подключается к volume командного проекта и не удаляет его данные. Административная учётная запись используется только для подготовки схемы.

## 3. Создать пользователя и схему

```sh
export WORKER_ADMIN_DATABASE_DSN='host=127.0.0.1 port=55432 dbname=graph_worker user=worker_admin'
export WORKER_DB_ROLE='graph_worker'
PGPASSWORD="$WORKER_POSTGRES_ADMIN_PASSWORD" python -m graph_service.db bootstrap
```

Команда создаёт ограниченный LOGIN и схему `worker`, принадлежащую ему. Повторный запуск сохраняет пароль существующего пользователя. Если схема уже принадлежит другому пользователю, команда останавливается и не меняет владельца.

Пользователь не получает права на таблицы Go. Bootstrap не отзывает существующие права PUBLIC во всей базе: если администратор ранее открывал таблицы всем пользователям, их ограничения нужно проверять отдельно.

### Использование существующей БД команды

Вместо отдельного Compose можно указать адрес существующего PostgreSQL в `WORKER_ADMIN_DATABASE_DSN`, выполнить bootstrap, затем подключиться под `graph_worker`. База должна уже существовать; создавать заново или очищать volume не требуется.

При запуске Python на хосте используется опубликованный адрес, обычно `127.0.0.1:5432`. Внутри Docker-сети основного проекта — `postgres:5432`. `localhost` внутри Python-контейнера означает сам контейнер, а не PostgreSQL.

Корневой Compose сам новые настройки Python не передаёт. Для включения подготовленной
БД используется `compose.worker-storage.yaml` из Python-каталога (см. запуск ниже).
Для работы на общей БД предварительно согласуйте административный доступ с её владельцем.

## 4. Применить миграции и проверить подключение

```sh
export WORKER_DATABASE_DSN='host=127.0.0.1 port=55432 dbname=graph_worker user=graph_worker'
export PGPASSWORD="$WORKER_DB_PASSWORD"
python -m graph_service.db migrate
python -m graph_service.db check
```

DSN допускает стандартный формат libpq или PostgreSQL URI. Пароль можно передать через `PGPASSWORD`; в диагностический вывод DSN не включается.

Runner проверяет номера и контрольные суммы миграций, применяет каждый файл и запись версии в одной транзакции. Одновременный запуск runner защищён advisory lock. Повторный запуск не применяет файлы заново. Изменять уже применённый файл нельзя: добавляется следующая миграция.

Миграции находятся в `src/graph_service/db/migrations/`. После применения создаются:

- `worker.jobs` — параметры задачи и признак отмены;
- `worker.job_transports` — исходы веток road/rail;
- `worker.received_commands` — команды и дедупликация;
- `worker.outgoing_events` — сохраняемые события для Kafka;
- `worker.osm_cache` — исходные железнодорожные ответы Overpass;
- `worker.schema_migrations` — служебные версии миграций.

Ограничения таблиц проверяют типы и связи. Репозитории дополнительно проверяют
переходы состояний и атомарно создают исход ветки вместе с событием.

## Запуск воркера с PostgreSQL

После успешных `bootstrap`, `migrate` и `check`:

```sh
export WORKER_STORAGE=postgres
python -m graph_service
```

Команда ожидает доступную Kafka согласно `KAFKA_BOOTSTRAP_SERVERS`. Для проверки
жизненного цикла с тестовым транспортом можно использовать `python -m graph_service --mock-kafka`;
без добавления команд тестовый транспорт просто ожидает работу.

При старте проверяются подключение и версии/контрольные суммы миграций. Ошибка
останавливает запуск, память не используется как неявная замена. Миграции сами не
выполняются. При завершении воркер сначала останавливает приём и дожидается использующих
БД операций/потоков, затем закрывает транспорт и пул.

### Основной командный Docker-стек

Не меняя корневой Compose, можно подключить override из `backend/python`.
Сначала поднимите PostgreSQL основного проекта:

```sh
docker compose --env-file ../../.env -f ../../compose.yaml up -d postgres
```

На **этой** БД выполните bootstrap и миграции командами выше, используя адрес хоста
и учётные данные администратора команды. Отдельная БД на 55432 из предыдущего примера
и основная БД — разные окружения; подготовка одной не подготавливает другую.

Затем задайте имя существующей базы команды вместо `your_team_database` и пароль
подготовленного graph_worker в WORKER_DB_PASSWORD:

```sh
export WORKER_CONTAINER_DATABASE_DSN='host=postgres port=5432 dbname=your_team_database user=graph_worker'
docker compose --env-file ../../.env \
  -f ../../compose.yaml -f compose.worker-storage.yaml up -d --build
```

Override передаёт настройки только graph-service и добавляет ожидание готовности
PostgreSQL. Используются основной volume и схема worker, заранее созданная в основной
БД. Ни параметры Go, ни его таблицы не меняются. Корневой `.env` передаётся Compose;
Python-команды на хосте по-прежнему читают переменные окружения, а не файл `.env`.

Проверка фактического Docker-запуска требует установленного Docker; команды не
заменяют интеграционную проверку на окружении команды.

## Интерфейс репозиториев

`PostgresWorkerRepository` и `MemoryWorkerRepository` используют общий интерфейс
`WorkerRepository`. Старая пара `JobRepository` / `MemoryJobRepository` сохранена
для совместимости импортов, но воркер её больше не использует. Новая реализация
в памяти предназначена для автономного запуска и тестов и не сохраняет данные после перезапуска.

Основные операции:

| Операция | Назначение |
|---|---|
| `accept_start(envelope)` | Зарегистрировать START, проверить дубликат и параметры, создать ветки |
| `start_branch(job_id, transport, command_id)` | Зафиксировать запуск и событие RUNNING |
| `complete_branch(envelope, command_id)` | В одной транзакции сохранить исход ветки и RESULT |
| `accept_cancel(envelope)` | Зафиксировать отмену и событие CANCELED, исключить устаревшие pending-события |
| `get_job(job_id)` | Прочитать параметры, ветки и команды |
| `get_events(job_id)` | Прочитать историю событий, включая superseded |
| `pending_events(limit, after_sequence=0)` | Выбрать страницу событий для отправки в порядке sequence_no |
| `response_events(job_id, command_id)` | Получить события ответа на конкретную команду |
| `mark_event_sent(job_id, message_id)` | Отметить подтверждённую отправку pending-события |
| `record_send_error(job_id, message_id, error)` | Сохранить ошибку, оставив событие pending |
| `command_ready(job_id, command_id)` | Проверить готовность по данным БД; Kafka offsets не подтверждаются |

Каждая изменяющая операция работает под блокировкой строки задачи. Ошибка откатывает
всю операцию. Первое сохранённое терминальное событие ветки не переписывается:
повторная обработка сохраняет его message_id и конверт. После отмены поздний результат
не сохраняется. Завершённые completed/failed ветки не запускаются повторно с тем же job_id.

`start_branch` допускает повторный запуск оставшейся running-ветки для восстановления
после перезапуска. Проверка, что вычисление не активно в текущем процессе, остаётся
обязанностью воркера. Репозиторий не захватывает распределённую аренду задачи.

Подтверждённое событие снова становится pending при повторном START. Это намеренная
повторная отправка с прежним ID; Inbox Go должен распознать дубликат. `handled` у команды
означает сохранённые исходы, а не отправку в Kafka. Отправитель должен дополнительно
проверять события, а consumer — порядок offsets в партиции.

Воркер сохраняет исход и событие до отправки, повторяет pending-события в фоне и
поднимает их при старте. Дубликат активного START не запускает второе вычисление;
каждый входящий Kafka-контекст ждёт готовности ответа. Для частично завершённой задачи
повторно используются готовые результаты, пересчитываются только незавершённые ветки.

Подтверждение Kafka выполняется после отправки всех необходимых исходов. Трекер
фиксирует подтверждённый offset только после успешного commit; при окончательной
ошибке БД/commit воркер останавливается, сохраняя возможность повторной доставки.
Завершение процесса само по себе не сохраняется как пользовательский CANCEL.

Один воркер может выполнять несколько задач, но не координирует несколько экземпляров
или передачу активной партиции другому consumer. Корректность этих сценариев не заявляется.

Использование пула (после bootstrap и миграций):

```python
from graph_service.config import StorageSettings
from graph_service.db.connection import create_pool
from graph_service.db.postgres_repository import PostgresWorkerRepository

settings = StorageSettings()
with create_pool(settings) as pool:
    pool.wait(timeout=settings.pool_timeout_sec)
    repository = PostgresWorkerRepository(pool)
    # command — KafkaEnvelope с корректными UUID.
    receipt = repository.accept_start(command)
```

В асинхронном коде законченная операция вызывается через
`await asyncio.to_thread(repository.accept_start, command)`. Пул закрывается после
завершения всех использующих его потоков. Репозиторий не закрывает переданный пул.

`PostgresOsmCacheRepository` / `MemoryOsmCacheRepository` предоставляют
`put(query, query_type, bounds, payload, ttl_seconds, format_version=1)` и
`get(query, query_type, format_version=1)`. Ключ учитывает точный запрос, его назначение
и версию. `get` возвращает только свежий payload либо None. Ошибочные ответы Overpass
не заменяют хороший кэш; валидный пустой elements сохраняется. Сеть и поиск файлов
репозитории не выполняют. Подключение этих операций к rail-пайплайну — следующий этап.

## 5. Проверки на отдельной тестовой БД

Обычный набор тестов не требует PostgreSQL:

```sh
OSM_OFFLINE_MODE=true python -m pytest tests/ -q
```

Тесты с меткой `postgres` без явной тестовой DSN пропускаются. Для них нужна одноразовая БД с именем, начинающимся на `rta_worker_test_`, и административный пользователь. Эти тесты удаляют и пересоздают **схему worker только в указанной тестовой БД**, а также временно создают тестовые роли и таблицы с уникальными именами.

Пример создания тестовой БД в отдельном Docker-окружении (выполнить один раз):

```sh
docker compose -f compose.postgres.yaml exec postgres \
  createdb -U worker_admin rta_worker_test_python
export WORKER_TEST_DATABASE_DSN='host=127.0.0.1 port=55432 dbname=rta_worker_test_python user=worker_admin'
PGPASSWORD="$WORKER_POSTGRES_ADMIN_PASSWORD" OSM_OFFLINE_MODE=true \
  python -m pytest tests/integration/test_storage_migrations.py -q
```

Рабочая `WORKER_DATABASE_DSN` для этих тестов не используется. Не указывайте рабочую базу под тестовым именем.

Проверяются повторное применение, изменение checksum, откат неудачного SQL-файла,
ограничения таблиц, ранняя отмена, неизменность существующего пароля bootstrap,
права пользователя и возврат соединения в пул после ошибки.

Общие сценарии репозиториев находятся в `tests/storage_contract.py`: варианты в памяти
проверяются всегда, PostgreSQL-варианты — в `tests/integration/test_worker_storage_postgres.py`.
Чтобы выполнить все PostgreSQL-проверки на выделенной тестовой БД:

```sh
PGPASSWORD="$WORKER_POSTGRES_ADMIN_PASSWORD" OSM_OFFLINE_MODE=true \
  python -m pytest tests/ -m postgres -q
```

Включены проверки атомарности при коллизии ID события, независимых исходов road/rail,
стабильности ID при повторах, отмены, TTL кэша и конкурентной регистрации дубликатов.

## Настройки

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `WORKER_DATABASE_DSN` | отсутствует | Подключение worker-пользователя |
| `WORKER_STORAGE` | `memory` | Хранилище воркера: memory или postgres |
| `WORKER_ADMIN_DATABASE_DSN` | отсутствует | Подключение администратора только для bootstrap |
| `WORKER_DB_ROLE` | `graph_worker` | Пользователь, создаваемый bootstrap |
| `WORKER_DB_PASSWORD` | интерактивный ввод при bootstrap | Пароль нового worker-пользователя |
| `WORKER_DB_POOL_MIN_SIZE` | `1` | Минимум соединений |
| `WORKER_DB_POOL_MAX_SIZE` | `4` | Максимум соединений |
| `WORKER_DB_CONNECT_TIMEOUT` | `5` | Таймаут подключения, секунды |
| `WORKER_DB_POOL_TIMEOUT` | `10` | Ожидание соединения, секунды |
| `WORKER_TEST_DATABASE_DSN` | отсутствует | Только одноразовая интеграционная БД |

Настройки `OSM_CACHE_BACKEND` и `OSM_CACHE_TTL_SECONDS` уже описаны в конфигурации,
но ещё не переключают кэширование в алгоритмах.

Для остановки отдельной БД с сохранением данных:

```sh
docker compose -f compose.postgres.yaml down
```

Удаление volume для обычного обновления схемы не требуется.
