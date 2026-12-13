-- Runs once, as the superuser, when the data volume is first initialised.
-- Creates the index database and installs pgvector in it. Schemas, tables and
-- roles (one schema per tier, a separate role for Tier 2; ADR-0003) are created
-- by the migrations, not here.
--
-- Everything in this database is derived from EHRbase and can be dropped and
-- rebuilt at any time.

CREATE DATABASE strata_index ENCODING 'UTF8' LOCALE 'C' TEMPLATE template0;

\c strata_index
CREATE EXTENSION vector;
