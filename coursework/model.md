# Модель предметной области и ER

Предметная область: регион с границей, задача анализа выбранной области, независимые расчёты автомобильной и железнодорожной сети, графы и показатели. Go хранит доступные пользователю регионы, задачи и результаты. Python worker сохраняет состояние исполнения, входящие команды, исходящие события и исходные rail OSM ответы.

## Go orchestrator: схема `public`

```mermaid
erDiagram
  REGIONS {
    uuid id PK
    text name UK
    text object_key UK
  }
  JOBS {
    uuid id PK
    uuid_array region_ids
    text_array transport_types
    text job_status
    float p1_latitude
    float p1_longitude
    float p2_latitude
    float p2_longitude
  }
  GRAPHS {
    uuid job_id PK, FK
    text transport_type PK
    jsonb graph
  }
  METRICS {
    uuid job_id PK, FK
    text transport_type PK
    jsonb metrics
  }
  ANALYSIS_WORK_OUTCOMES {
    uuid job_id PK, FK
    text transport_type PK
    text error_code
    text error_message
  }
  OUTBOX {
    uuid id PK
    uuid job_id FK
    text command_type
    jsonb payload
    text status_message
  }
  INBOX {
    uuid id PK
    uuid job_id FK
  }
  JOBS ||--o{ GRAPHS : has
  JOBS ||--o{ METRICS : has
  JOBS ||--o{ ANALYSIS_WORK_OUTCOMES : has
  JOBS ||--o{ OUTBOX : sends
  JOBS ||--o{ INBOX : receives
```

`jobs.region_ids` — массив UUID выбранных регионов. После миграции 0013 обычного FK из `jobs` в `regions` **нет**; Go проверяет выбранные регионы на уровне приложения. Граница хранится как GeoJSON-объект в MinIO, а `regions.object_key` указывает на него. Для `graphs`, `metrics`, `analysis_work_outcomes` составной PK `(job_id, transport_type)` допускает отдельные результаты road/rail. Источник: `backend/orchestrator-service/migrations/0001`–`0014`.

## Python worker: схема `worker`

```mermaid
erDiagram
  JOBS {
    uuid job_id PK
    jsonb request_payload
    text request_hash
    timestamp cancel_requested_at
  }
  JOB_TRANSPORTS {
    uuid job_id PK, FK
    text transport_type PK
    text status
    int attempt_count
    text error_code
  }
  RECEIVED_COMMANDS {
    uuid message_id PK
    uuid job_id FK
    text command_type
    jsonb envelope
    text status
  }
  OUTGOING_EVENTS {
    uuid message_id PK
    uuid job_id FK
    uuid source_command_id FK
    text transport_type FK
    text event_key
    jsonb envelope
    text delivery_status
  }
  OSM_CACHE {
    text cache_key PK
    text query_type
    text query_text
    jsonb bounds
    jsonb payload
    timestamp expires_at
  }
  JOBS ||--o{ JOB_TRANSPORTS : contains
  JOBS ||--o{ RECEIVED_COMMANDS : receives
  JOBS ||--o{ OUTGOING_EVENTS : emits
  RECEIVED_COMMANDS ||--o{ OUTGOING_EVENTS : source
  JOB_TRANSPORTS o|--o{ OUTGOING_EVENTS : transport
```

`outgoing_events` ссылается на команду по `(job_id, source_command_id)` и при наличии `transport_type` — на ветку `(job_id, transport_type)`. У глобальных событий отмены/валидации транспорт `NULL`. `osm_cache` не связан FK с задачами: ключ зависит от точного Overpass-запроса, типа ответа и версии формата. `worker.schema_migrations` — служебная таблица версий, а не шестая прикладная сущность. Источник: `backend/python/src/graph_service/db/migrations/0001_worker_storage.sql`.
