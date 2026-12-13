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
-- them already. A role that exists is left exactly as it is; check_roles.sql,
-- which the runner executes after the migrations and at every later init,
-- refuses the index if the roles are not what this file would have created.
--
-- Privileges are granted table by table: a table added by a later migration
-- is closed to everyone until that migration grants it.

DO $roles$
DECLARE
    role_name text;
    created   boolean;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['strata_writer', 'strata_reader', 'strata_reader_t2'] LOOP
        BEGIN
            EXECUTE format('CREATE ROLE %I NOLOGIN', role_name);
            created := true;
        EXCEPTION WHEN duplicate_object OR unique_violation THEN
            created := false;
        END;
        -- The Tier 2 reader can read everything the reader can. Only a role
        -- made here is given the membership: one that was there already and
        -- lacks it was made by someone else, and check_roles.sql says so.
        IF created AND role_name = 'strata_reader_t2' THEN
            GRANT strata_reader TO strata_reader_t2;
        END IF;
    END LOOP;
END
$roles$;

REVOKE ALL ON SCHEMA tier0, tier1, tier2 FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Functions. PostgreSQL lets everyone execute a new function by default, and
-- a SECURITY DEFINER function runs with its owner's rights, so one careless
-- function could hand Tier 2 to any role. From here on, a function created in
-- this database by the role that runs the migrations is executable by nobody
-- else until it is granted. (The default can only be changed for the whole
-- database, not per schema.) pgvector's functions are not touched: searching
-- needs them, and they read no table.
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA tier0, tier1, tier2 FROM PUBLIC;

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
GRANT SELECT, INSERT, UPDATE, DELETE ON public.edges TO strata_writer;
-- In meta the writer moves the three values that change with ingestion. What
-- the index was built with (model, dimension, text search configuration) is
-- fixed by init, and the single row can be neither added to nor removed.
GRANT SELECT ON public.meta, public.schema_migrations TO strata_writer;
GRANT UPDATE (rules_version, as_of, ingestion_watermark) ON public.meta TO strata_writer;
