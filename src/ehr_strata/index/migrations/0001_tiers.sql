-- Index schema, version 1 (SPEC section 8, ADR-0003, ADR-0013, ADR-0017).
--
-- One schema per tier, each with the same three tables. A record that belongs
-- to several tiers has one row in each. Tier 2 shares no table with the others.
--
-- The embedding model and its dimension are fixed for the life of the index.
-- They reach this file as two settings, which the migration runner sets for
-- the transaction and which can be set by hand in psql:
--
--   SET strata.embedding_model_id = 'hashing-256';
--   SET strata.embedding_dim = '256';
--
-- (By hand, run schema_migrations.sql first: 0002 grants on the table it creates.)
--
-- Up to 2,000 dimensions the column is pgvector's "vector"; from 2,001 to
-- 4,000 it is "halfvec". Those are the largest sizes an HNSW index accepts in
-- pgvector 1.0.0, and without the index there is no search.

CREATE EXTENSION IF NOT EXISTS vector;

-- One row: what this index was built with.
CREATE TABLE public.meta (
    singleton           boolean     PRIMARY KEY DEFAULT true CHECK (singleton),
    embedding_model_id  text        NOT NULL CHECK (embedding_model_id <> ''),
    embedding_dim       integer     NOT NULL CHECK (embedding_dim BETWEEN 1 AND 4000),
    embedding_type      text        NOT NULL CHECK (embedding_type IN ('vector', 'halfvec')),
    rules_version       text,          -- version of rules/tier_model.yaml last applied
    as_of               timestamptz,   -- reference instant of the stored memberships
    ingestion_watermark timestamptz,   -- newest time_committed that has been ingested
    created_at          timestamptz NOT NULL DEFAULT now()
);

DO $migration$
DECLARE
    model_id text := current_setting('strata.embedding_model_id', true);
    dim_text text := current_setting('strata.embedding_dim', true);
    dim      integer;
    kind     text;
    norm     text;
    tier     text;
    band     text;
    entry    text;
BEGIN
    IF model_id IS NULL OR model_id = '' THEN
        RAISE EXCEPTION 'strata.embedding_model_id is not set';
    END IF;
    IF dim_text IS NULL OR dim_text !~ '^[0-9]{1,4}$' THEN
        RAISE EXCEPTION 'strata.embedding_dim is not set to a whole number';
    END IF;
    dim := dim_text::integer;
    IF dim < 1 OR dim > 4000 THEN
        RAISE EXCEPTION 'strata.embedding_dim must be between 1 and 4000, not %', dim;
    END IF;

    IF dim <= 2000 THEN
        kind := 'vector';
        norm := 'vector_norm(embedding)';
    ELSE
        kind := 'halfvec';
        norm := 'l2_norm(embedding)';
    END IF;

    INSERT INTO public.meta (embedding_model_id, embedding_dim, embedding_type)
    VALUES (model_id, dim, kind);

    FOREACH tier IN ARRAY ARRAY['tier0', 'tier1', 'tier2'] LOOP
        IF tier = 'tier0' THEN
            -- ADR-0013: every Tier 0 row is in the current or the past band.
            band  := 'band IS NOT NULL AND band IN (''current'', ''past'')';
            entry := 'WHERE band = ''current''';
        ELSE
            band  := 'band IS NULL';
            entry := '';
        END IF;

        EXECUTE format('CREATE SCHEMA %I', tier);

        -- Provenance is NOT NULL: no row can exist without the composition
        -- version it came from and the path of the entry inside it (I2).
        -- %% is a literal percent sign inside format().
        EXECUTE format($sql$
            CREATE TABLE %1$I.records (
                record_id           text        PRIMARY KEY CHECK (record_id <> ''),
                ehr_id              uuid        NOT NULL,
                composition_uid     text        NOT NULL CHECK (composition_uid ~
                    ('^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}'
                     || '::[^[:space:]:]+(:[^[:space:]:]+)*'
                     || '::[1-9][0-9]*(\.[1-9][0-9]*\.[1-9][0-9]*)?$')),
                versioned_object_id text        GENERATED ALWAYS AS
                    (split_part(composition_uid, '::', 1)) STORED,
                entry_path          text        NOT NULL CHECK (entry_path <> ''),
                template_id         text        NOT NULL CHECK (template_id <> ''),
                archetype_node_id   text        NOT NULL CHECK (archetype_node_id <> ''),
                time_committed      timestamptz NOT NULL,
                entry_time          timestamptz,
                band                text        CHECK (%4$s),
                text                text        NOT NULL,
                embedding           %2$s(%3$s)  NOT NULL CHECK (%5$s > 0),
                fts                 tsvector    GENERATED ALWAYS AS
                    (to_tsvector('english'::regconfig, text)) STORED,
                rules_fired         text[]      NOT NULL,
                as_of               timestamptz NOT NULL
            )
        $sql$, tier, kind, dim, band, norm);

        EXECUTE format(
            'CREATE INDEX records_embedding_hnsw ON %I.records USING hnsw (embedding %s) %s',
            tier, kind || '_cosine_ops', entry);
        EXECUTE format('CREATE INDEX records_fts ON %I.records USING gin (fts)', tier);
        EXECUTE format('CREATE INDEX records_ehr_time ON %I.records (ehr_id, entry_time)', tier);
        EXECUTE format(
            'CREATE INDEX records_ehr_archetype ON %I.records (ehr_id, archetype_node_id)', tier);
        EXECUTE format(
            'CREATE INDEX records_versioned_object ON %I.records (versioned_object_id)', tier);

        -- ordinal is the position in CanonicalRecord.codes, so the tuple
        -- comes back in its order.
        EXECUTE format($sql$
            CREATE TABLE %1$I.codes (
                record_id   text    NOT NULL REFERENCES %1$I.records ON DELETE CASCADE,
                ordinal     integer NOT NULL CHECK (ordinal >= 0),
                terminology text    NOT NULL CHECK (terminology <> ''),
                code        text    NOT NULL CHECK (code <> ''),
                display     text,
                path        text    NOT NULL CHECK (path <> ''),
                PRIMARY KEY (record_id, ordinal)
            )
        $sql$, tier);
        EXECUTE format('CREATE INDEX codes_code ON %I.codes (terminology, code)', tier);

        -- Numbers stay numbers (I3): the magnitude is double precision, never
        -- text, with its UCUM unit beside it. A filter compares magnitudes
        -- only between rows with the same units.
        EXECUTE format($sql$
            CREATE TABLE %1$I.quantities (
                record_id    text             NOT NULL REFERENCES %1$I.records ON DELETE CASCADE,
                ordinal      integer          NOT NULL CHECK (ordinal >= 0),
                name         text             NOT NULL CHECK (name <> ''),
                terminology  text,
                code         text,
                code_display text,
                code_path    text,
                magnitude    double precision NOT NULL
                    CHECK (magnitude NOT IN ('NaN', 'Infinity', '-Infinity')),
                units        text             NOT NULL,
                path         text             NOT NULL CHECK (path <> ''),
                PRIMARY KEY (record_id, ordinal),
                -- The analyte code is there as a whole or not at all.
                CHECK ((terminology IS NULL) = (code IS NULL)),
                CHECK ((code IS NULL) = (code_path IS NULL)),
                CHECK (code IS NOT NULL OR code_display IS NULL),
                CHECK (terminology <> '' AND code <> '' AND code_path <> '')
            )
        $sql$, tier);
        EXECUTE format(
            'CREATE INDEX quantities_name ON %I.quantities (name, units, magnitude)', tier);
        EXECUTE format(
            'CREATE INDEX quantities_code ON %I.quantities (terminology, code, units, magnitude)',
            tier);
    END LOOP;
END
$migration$;

-- Edges between records of Tier 0 and Tier 1. Readable without the Tier 2
-- scope, so an edge with either end in Tier 2 is refused here: its record ID
-- and evidence would otherwise be visible to a reader who may not see Tier 2.
CREATE TABLE public.edges (
    ehr_id        uuid             NOT NULL,
    src_record_id text             NOT NULL CHECK (src_record_id <> ''),
    dst_record_id text             NOT NULL CHECK (dst_record_id <> ''),
    src_tier      smallint         NOT NULL CHECK (src_tier IN (0, 1)),
    dst_tier      smallint         NOT NULL CHECK (dst_tier IN (0, 1)),
    edge_type     text             NOT NULL CHECK (edge_type IN ('rm_link', 'shared_code', 'same_composition', 'same_folder', 'item_tag', 'condition_to_family_history', 'condition_to_variant', 'drug_to_variant', 'patient_to_relative')),
    source        text             NOT NULL CHECK (source <> ''),
    evidence      jsonb            NOT NULL
        CHECK (jsonb_typeof(evidence) = 'object' AND evidence <> '{}'::jsonb),
    weight        double precision NOT NULL
        CHECK (weight NOT IN ('NaN', 'Infinity', '-Infinity')),
    PRIMARY KEY (src_record_id, src_tier, dst_record_id, dst_tier, edge_type, source)
);
CREATE INDEX edges_ehr ON public.edges (ehr_id);
CREATE INDEX edges_dst ON public.edges (dst_record_id, dst_tier);

-- Edges with at least one end in Tier 2.
CREATE TABLE tier2.edges (
    ehr_id        uuid             NOT NULL,
    src_record_id text             NOT NULL CHECK (src_record_id <> ''),
    dst_record_id text             NOT NULL CHECK (dst_record_id <> ''),
    src_tier      smallint         NOT NULL CHECK (src_tier IN (0, 1, 2)),
    dst_tier      smallint         NOT NULL CHECK (dst_tier IN (0, 1, 2)),
    edge_type     text             NOT NULL CHECK (edge_type IN ('rm_link', 'shared_code', 'same_composition', 'same_folder', 'item_tag', 'condition_to_family_history', 'condition_to_variant', 'drug_to_variant', 'patient_to_relative')),
    source        text             NOT NULL CHECK (source <> ''),
    evidence      jsonb            NOT NULL
        CHECK (jsonb_typeof(evidence) = 'object' AND evidence <> '{}'::jsonb),
    weight        double precision NOT NULL
        CHECK (weight NOT IN ('NaN', 'Infinity', '-Infinity')),
    PRIMARY KEY (src_record_id, src_tier, dst_record_id, dst_tier, edge_type, source),
    CHECK (src_tier = 2 OR dst_tier = 2)
);
CREATE INDEX edges_ehr ON tier2.edges (ehr_id);
CREATE INDEX edges_dst ON tier2.edges (dst_record_id, dst_tier);
