-- The record of which migrations have run. Created by the runner before the
-- first migration; safe to run again.

CREATE TABLE IF NOT EXISTS public.schema_migrations (
    version    integer     PRIMARY KEY CHECK (version > 0),
    name       text        NOT NULL,
    checksum   text        NOT NULL,   -- sha256 of the file as it was applied
    applied_at timestamptz NOT NULL DEFAULT now()
);
