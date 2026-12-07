CREATE TABLE worker.jobs (
    job_id UUID PRIMARY KEY,
    request_payload JSONB,
    request_hash TEXT,
    cancel_requested_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT jobs_request_pair CHECK (
        (request_payload IS NULL AND request_hash IS NULL)
        OR (request_payload IS NOT NULL AND request_hash IS NOT NULL
            AND jsonb_typeof(request_payload) = 'object'
            AND request_hash ~ '^[0-9a-f]{64}$')
    )
);

CREATE TABLE worker.job_transports (
    job_id UUID NOT NULL REFERENCES worker.jobs(job_id) ON DELETE CASCADE,
    transport_type TEXT NOT NULL CHECK (transport_type IN ('road', 'rail')),
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed', 'canceled')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    error_code TEXT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    PRIMARY KEY (job_id, transport_type),
    CONSTRAINT branch_finished_at CHECK (
        (status IN ('completed', 'failed', 'canceled')) = (finished_at IS NOT NULL)
    ),
    CONSTRAINT branch_started_at CHECK (status <> 'running' OR started_at IS NOT NULL),
    CONSTRAINT branch_error_pair CHECK ((error_code IS NULL) = (error_message IS NULL))
);

CREATE TABLE worker.received_commands (
    message_id UUID PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES worker.jobs(job_id) ON DELETE CASCADE,
    command_type TEXT NOT NULL CHECK (command_type IN ('START', 'CANCEL')),
    envelope JSONB NOT NULL,
    envelope_hash TEXT NOT NULL CHECK (envelope_hash ~ '^[0-9a-f]{64}$'),
    status TEXT NOT NULL DEFAULT 'received' CHECK (status IN ('received', 'handled', 'rejected')),
    rejection_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, message_id),
    CONSTRAINT command_envelope CHECK ((
        jsonb_typeof(envelope) = 'object'
        AND envelope->>'message_id' = message_id::text
        AND envelope->>'job_id' = job_id::text
        AND envelope->>'type' = command_type
        AND jsonb_typeof(envelope->'payload') = 'object'
    ) IS TRUE),
    CONSTRAINT command_rejection CHECK ((status = 'rejected') = (rejection_reason IS NOT NULL))
);

CREATE TABLE worker.outgoing_events (
    message_id UUID PRIMARY KEY,
    sequence_no BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
    job_id UUID NOT NULL REFERENCES worker.jobs(job_id) ON DELETE CASCADE,
    source_command_id UUID NOT NULL,
    transport_type TEXT CHECK (transport_type IN ('road', 'rail')),
    event_key TEXT NOT NULL CHECK (event_key <> ''),
    event_type TEXT NOT NULL CHECK (event_type IN ('STATUS', 'RESULT')),
    envelope JSONB NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (delivery_status IN ('pending', 'sent', 'superseded')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at TIMESTAMPTZ,
    last_error TEXT,
    UNIQUE (job_id, event_key),
    FOREIGN KEY (job_id, source_command_id)
        REFERENCES worker.received_commands(job_id, message_id) ON DELETE CASCADE,
    FOREIGN KEY (job_id, transport_type)
        REFERENCES worker.job_transports(job_id, transport_type) ON DELETE CASCADE,
    CONSTRAINT event_envelope CHECK ((
        jsonb_typeof(envelope) = 'object'
        AND envelope->>'message_id' = message_id::text
        AND envelope->>'job_id' = job_id::text
        AND envelope->>'type' = event_type
        AND jsonb_typeof(envelope->'payload') = 'object'
        AND (envelope->>'transport_type') IS NOT DISTINCT FROM transport_type
        AND (
            (event_type = 'STATUS' AND envelope->'payload'->>'status' IN ('running', 'canceled'))
            OR (event_type = 'RESULT' AND envelope->'payload'->>'status' IN ('completed', 'failed'))
        )
    ) IS TRUE),
    CONSTRAINT event_slot CHECK ((
        (event_key = 'cancel' AND transport_type IS NULL
            AND event_type = 'STATUS' AND envelope->'payload'->>'status' = 'canceled')
        OR (transport_type IS NOT NULL AND event_key = 'running:' || transport_type
            AND event_type = 'STATUS' AND envelope->'payload'->>'status' = 'running')
        OR (transport_type IS NOT NULL AND event_key = 'terminal:' || transport_type
            AND event_type = 'RESULT')
        OR (transport_type IS NULL AND event_key = 'validation:' || source_command_id::text
            AND event_type = 'RESULT' AND envelope->'payload'->>'status' = 'failed'
            AND envelope->'payload'->'error'->>'code' IN ('invalid_parameters', 'unsupported_transport'))
    ) IS TRUE),
    CONSTRAINT sent_event_timestamp CHECK (delivery_status <> 'sent' OR sent_at IS NOT NULL)
);

CREATE INDEX outgoing_pending_sequence ON worker.outgoing_events(sequence_no)
    WHERE delivery_status = 'pending';
CREATE INDEX outgoing_job_sequence ON worker.outgoing_events(job_id, sequence_no);
CREATE INDEX received_commands_job ON worker.received_commands(job_id);

CREATE TABLE worker.osm_cache (
    cache_key TEXT PRIMARY KEY CHECK (cache_key ~ '^[0-9a-f]{64}$'),
    query_type TEXT NOT NULL CHECK (query_type IN ('rail_ways', 'rail_objects')),
    query_text TEXT NOT NULL CHECK (query_text <> ''),
    format_version INTEGER NOT NULL CHECK (format_version > 0),
    bounds JSONB NOT NULL CHECK (jsonb_typeof(bounds) = 'object'),
    payload JSONB NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT cache_payload CHECK ((
        jsonb_typeof(payload) = 'object' AND jsonb_typeof(payload->'elements') = 'array'
    ) IS TRUE),
    CONSTRAINT cache_expiry CHECK (expires_at > fetched_at)
);

CREATE INDEX osm_cache_expiry ON worker.osm_cache(expires_at);
