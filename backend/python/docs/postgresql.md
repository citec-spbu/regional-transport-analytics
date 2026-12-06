# PostgreSQL для Python-сервиса

## Что реализовано на этом этапе

Подготовка схемы `worker`, SQL-миграции, пул соединений, команды проверки подключения
и транзакционные репозитории задач, событий и OSM-кэша.

**Kafka-воркер подключён к новым репозиториям.** По умолчанию используется новая
реализация в памяти; `WORKER_STORAGE=postgres` включает PostgreSQL. Отправка событий
идёт через сохранённую очередь. `OSM_CACHE_BACKEND=postgres` подключает PostgreSQL-кэш
исходных железнодорожных данных к rail-пайплайну.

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
репозитории не выполняют; загрузчик rail использует их перед запросом Overpass.

## Кэш железнодорожных данных OSM

После подготовки схемы и подключения WORKER_DATABASE_DSN/PGPASSWORD:

```sh
export OSM_CACHE_BACKEND=postgres
export OSM_CACHE_TTL_SECONDS=604800
export OSM_OFFLINE_MODE=false
export WORKER_STORAGE=postgres
python -m graph_service
```

`compose.worker-storage.yaml` включает этот кэш по умолчанию. Значение
`OSM_CACHE_BACKEND=file` оставляет прежний файловый путь загрузки. Кэш пока покрывает
только железнодорожные пути и объекты; дороги/склады через OSMnx не переводились в БД.

Правила онлайн-режима с PostgreSQL-кэшем:

1. Для bbox формируются два точных Overpass-запроса: rail_ways и rail_objects.
2. Свежий ответ читается из worker.osm_cache без обращения к Overpass.
3. Промах или истёкший срок вызывает сетевую загрузку и сохранение успешного ответа.
4. Ошибочные/частичные ответы не записываются. Валидный пустой elements допускается.
5. Локальные JSON-файлы и автоматически найденные демо-фикстуры не обходят TTL.
6. Если обновление не удалось, старый ответ не выдаётся как актуальный и его срок не продлевается.

Ключ учитывает точный текст запроса, назначение и версию формата. Наличие данных для
целого региона не означает попадание для произвольного вложенного bbox. Пространственный
поиск по регионам и PostGIS в этой версии не используются.

Граф и станции одного расчёта строятся по одному загруженному набору ответов. Даже
при refetch два запроса выполняются один раз на анализ, затем используются повторно
для извлечения станций. Разные задания с одинаковыми запросами могут использовать
одни исходные данные, но сами графы/метрики рассчитываются для каждого задания.

### Принудительное обновление

Существующий CLI поддерживает обход свежего кэша:

```sh
OSM_CACHE_BACKEND=postgres OSM_OFFLINE_MODE=false \
  python main.py --rail --bbox 59.795 30.385 59.824 30.441 --refetch
```

Также доступен программный `AnalysisRequest(refetch=True, ...)`. Формат Kafka START
не расширялся: новый параметр в Go API не добавляется. В CLI открывается пул только
для онлайн PostgreSQL-кэша; WORKER_STORAGE относится к Kafka-воркеру.

### Пул, офлайн-режим и ошибки

Задачи воркера и кэш используют один пул, когда оба настроены на PostgreSQL.
Можно оставить WORKER_STORAGE=memory и подключить только PostgreSQL-кэш.
Ошибка чтения/записи выбранного кэша не приводит к неявному обходу через файлы или
Overpass: она останавливает воркер без подтверждения входящей команды. Сетевая ошибка
Overpass остаётся ошибкой получения OSM-данных и обрабатывается отдельно.

При OSM_OFFLINE_MODE=true загрузчик использует явные фикстуры, включая запуск с refetch,
не читает и не обновляет PostgreSQL-кэш. Если хранилище задач тоже memory, БД для такого
запуска не нужна. При WORKER_STORAGE=postgres она остаётся нужна для задач и событий.
Отсутствие офлайн-фикстуры вызывает ошибку без попытки обратиться к сети.

В логах виден источник: `source=overpass cache=miss_or_expired`,
`source=overpass cache=refetch`, `source=postgres cache=hit` или существующий OFFLINE/file.
Записи можно посмотреть запросом:

```sql
SELECT query_type, bounds, fetched_at, expires_at,
       jsonb_array_length(payload->'elements') AS elements_count
FROM worker.osm_cache
ORDER BY fetched_at DESC;
```

Проверки загрузчика и реального pipeline:

```sh
OSM_OFFLINE_MODE=true python -m pytest tests/unit/test_rail_osm_cache.py tests/unit/test_cache_runtime.py -q
PGPASSWORD="$WORKER_POSTGRES_ADMIN_PASSWORD" OSM_OFFLINE_MODE=true \
  python -m pytest tests/integration/test_rail_cache_postgres.py -q
```

Тесты подменяют Overpass, поэтому публичный API для них не требуется. PostgreSQL-набор
использует отдельную WORKER_TEST_DATABASE_DSN с теми же ограничениями безопасности,
что и остальные интеграционные тесты ниже.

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

## Восстановление и проверка совместимости

Общие сценарии отказов находятся в `tests/worker_recovery_support.py`. Они выполняются
для реализации в памяти и, при настроенной тестовой DSN, для PostgreSQL:

```sh
OSM_OFFLINE_MODE=true python -m pytest tests/unit/test_worker_recovery.py -q
PGPASSWORD="$WORKER_POSTGRES_ADMIN_PASSWORD" OSM_OFFLINE_MODE=true \
  python -m pytest tests/integration/test_worker_postgres_runtime.py -q
```

Проверяются:

- ошибка сохранения одной ветки при заблокированном соседнем вычислении;
- сбой после COMMIT результата, до публикации;
- сбой после принятия события транспортом, до отметки sent;
- новый экземпляр воркера после частичного завершения road/rail;
- отмена частично завершённой задачи, поздний результат и повтор START после перезапуска;
- CANCEL до START с сохранением запрета запуска;
- отсутствие голодания поздних событий за постоянно сбойной первой страницей очереди;
- чтение сохранённых событий после закрытия старого и открытия нового PostgreSQL-пула.

При фатальной ошибке хранения/commit воркер немедленно сообщает об ошибке и подаёт
сигнал завершения всем активным вычислениям, не записывая пользовательский CANCEL.
Закрытие ресурсов по-прежнему дожидается кооперативного завершения потоков. Ошибка
одной ветки больше не скрывается до окончания её медленного соседа.

### Настоящий DTO и валидатор Go

На компьютере с Go-версией из `backend/orchestrator-service/go.mod` можно выполнить:

```sh
WORKER_RUN_GO_CONTRACT=1 OSM_OFFLINE_MODE=true \
  python -m pytest tests/integration/test_go_event_contract.py -q
```

Тест получает события от работающего Python-воркера: road/rail, ошибки параметров,
неподдерживаемый транспорт, ошибку вычисления и общую отмену. Временный Go overlay
подключает пробу к существующему пакету consumer. События декодируются настоящим
Go DTO и проверяются его `validateInboxMessage`; исходные файлы Go не меняются.
Сборка использует временные копии go.mod/go.sum через `-modfile` и `-mod=readonly`
([описание флага](https://go.dev/ref/mod#build-commands)). Для сборки могут понадобиться зависимости Go
из кэша или доступ к их загрузке. Автоматическая загрузка другого Go toolchain отключена.

Эта проверка не запускает Kafka, HTTP API и PostgreSQL-адаптер Go. Она подтверждает
совместимость формата, но не заменяет проверку Inbox, применения результатов и отмены
на полном командном стеке. Без явного opt-in Go-проверка пропускается; отсутствие Go
при запрошенном opt-in считается ошибкой подготовки окружения.

Если проверки запускаются на PGlite, их результат следует отличать от обычного
PostgreSQL: PGlite Socket не воспроизводит независимые конкурентные серверные сессии.
Для полной проверки нужны PostgreSQL 17, Kafka и Go в окружении команды.

## Настройки

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `WORKER_DATABASE_DSN` | отсутствует | Подключение worker-пользователя |
| `WORKER_STORAGE` | `memory` | Хранилище воркера: memory или postgres |
| `OSM_CACHE_BACKEND` | `file` | Источник кэша rail: file или postgres |
| `OSM_CACHE_TTL_SECONDS` | `604800` | Срок актуальности ответа в PostgreSQL, секунды |
| `WORKER_ADMIN_DATABASE_DSN` | отсутствует | Подключение администратора только для bootstrap |
| `WORKER_DB_ROLE` | `graph_worker` | Пользователь, создаваемый bootstrap |
| `WORKER_DB_PASSWORD` | интерактивный ввод при bootstrap | Пароль нового worker-пользователя |
| `WORKER_DB_POOL_MIN_SIZE` | `1` | Минимум соединений |
| `WORKER_DB_POOL_MAX_SIZE` | `4` | Максимум соединений |
| `WORKER_DB_CONNECT_TIMEOUT` | `5` | Таймаут подключения, секунды |
| `WORKER_DB_POOL_TIMEOUT` | `10` | Ожидание соединения, секунды |
| `WORKER_TEST_DATABASE_DSN` | отсутствует | Только одноразовая интеграционная БД |

После остановки воркера пул закрывается только после завершения использующих его потоков.

Для остановки отдельной БД с сохранением данных:

```sh
docker compose -f compose.postgres.yaml down
```

Удаление volume для обычного обновления схемы не требуется.
