-- Removes the whole index. Everything in it is derived from EHRbase, so this
-- loses nothing that `strata rebuild` cannot bring back (invariant I1).
--
-- Left in place on purpose: the pgvector extension, and the three roles.
-- Roles belong to the server, not to this database; they hold no data, and
-- another index database on the same server may be using them.

DROP SCHEMA IF EXISTS tier0 CASCADE;
DROP SCHEMA IF EXISTS tier1 CASCADE;
DROP SCHEMA IF EXISTS tier2 CASCADE;
DROP TABLE IF EXISTS public.edges;
DROP TABLE IF EXISTS public.meta;
DROP TABLE IF EXISTS public.schema_migrations;

-- 0002_roles.sql closed new functions to PUBLIC; put PostgreSQL's default back.
ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO PUBLIC;
