-- Roles and grants (SPEC section 8, invariant I4).
--
--   strata_writer     ingestion: reads and writes rows in every tier
--   strata_reader     reads tier0, tier1 and public; nothing in tier2
--   strata_reader_t2  strata_reader plus tier2
--
-- All three are groups without login. A deployment creates its own login
-- roles (with passwords from the environment, never from a file here) and
-- makes each a member of one group.
--
-- Roles belong to the server, so another index database may have created
-- them already. Privileges are granted table by table: a table added by a
-- later migration is closed to everyone until that migration grants it.

DO $roles$
DECLARE
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['strata_writer', 'strata_reader', 'strata_reader_t2'] LOOP
        BEGIN
            EXECUTE format('CREATE ROLE %I NOLOGIN', role_name);
        EXCEPTION WHEN duplicate_object OR unique_violation THEN
            NULL;
        END;
    END LOOP;
END
$roles$;

-- The Tier 2 reader can read everything the reader can.
GRANT strata_reader TO strata_reader_t2;

REVOKE ALL ON SCHEMA tier0, tier1, tier2 FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Reader: the two lower tiers and the shared tables.
GRANT USAGE ON SCHEMA tier0, tier1 TO strata_reader;
GRANT SELECT ON tier0.records, tier0.codes, tier0.quantities TO strata_reader;
GRANT SELECT ON tier1.records, tier1.codes, tier1.quantities TO strata_reader;
GRANT SELECT ON public.edges, public.meta, public.schema_migrations TO strata_reader;

-- Tier 2 reader: the only read grant on tier2 in the whole schema.
GRANT USAGE ON SCHEMA tier2 TO strata_reader_t2;
GRANT SELECT ON tier2.records, tier2.codes, tier2.quantities, tier2.edges TO strata_reader_t2;

-- Writer: rows in every tier, but no DDL and no say over the migrations.
GRANT USAGE ON SCHEMA tier0, tier1, tier2 TO strata_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON tier0.records, tier0.codes, tier0.quantities TO strata_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON tier1.records, tier1.codes, tier1.quantities TO strata_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON tier2.records, tier2.codes, tier2.quantities, tier2.edges TO strata_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.edges, public.meta TO strata_writer;
GRANT SELECT ON public.schema_migrations TO strata_writer;
