-- -----------------------------------------------------------------------------
-- OncoSplice Agent index build
--
-- Run AFTER loading the dump:
--     psql -d oncosplice_db -f db/build_indices.sql
--
-- These indices accelerate the query shapes issued by the OncoSplice Agent's
-- deterministic SQL operators. Each operator's target column is listed in
-- the comment above its index block.
--
-- Conservative: we use plain b-tree indices for equality lookups and a
-- single trigram GIN index on `survival.uid` because the survival operators
-- use ``uid LIKE '%<gene>%'`` (the event UID embeds the gene symbol).
--
-- All statements use IF NOT EXISTS so this script is idempotent.
-- -----------------------------------------------------------------------------

\timing on
\echo '=== Building OncoSplice Agent indices ==='

-- pg_trgm for LIKE '%gene%' lookups on survival.uid
CREATE EXTENSION IF NOT EXISTS pg_trgm;


-- -----------------------------------------------------------------------------
-- Global / cross-cancer tables
-- -----------------------------------------------------------------------------

-- survival: query_gene(aspect='survival'), rank(scope='cohorts'),
-- rank(scope='events'), query_event(aspect='survival')
CREATE INDEX IF NOT EXISTS idx_survival_cancer          ON survival(cancer);
CREATE INDEX IF NOT EXISTS idx_survival_uid_trgm        ON survival USING gin (uid gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_survival_cancer_loghr    ON survival(cancer, loghr);
CREATE INDEX IF NOT EXISTS idx_survival_lrtpvalue       ON survival(lrtpvalue);

-- cluster_annotation: list_entities(kind='cancers'|'clusters'),
-- query_gene(aspect='by_signature') join, search_annotations
CREATE INDEX IF NOT EXISTS idx_cluster_annotation_cancer
    ON cluster_annotation(cancer);
CREATE INDEX IF NOT EXISTS idx_cluster_annotation_cancer_original
    ON cluster_annotation(cancer, original);

-- supersig: future cross-cancer queries
CREATE INDEX IF NOT EXISTS idx_supersig_cancer_name     ON supersig(cancer_name);
CREATE INDEX IF NOT EXISTS idx_supersig_signature_name  ON supersig(signature_name);

-- sigtranslate / neo_cluster_synonym lookups
CREATE INDEX IF NOT EXISTS idx_sigtranslate_cancer      ON sigtranslate(cancer);
CREATE INDEX IF NOT EXISTS idx_neo_cluster_synonym_clusterid
    ON neo_cluster_synonym(clusterid);


-- -----------------------------------------------------------------------------
-- Per-cancer tables — generated programmatically for all 24 TCGA cohorts + gtex
--
-- For each cancer code we add:
--   {c}_fullsig(gene)              → query_gene(aspect='events' | 'by_signature')
--   {c}_fullsig(signature_name)    → query_signature(aspect='events' | 'genes')
--   {c}_fulldegene(symbol)         → query_gene(aspect='deg')
--   {c}_fulldegene(signature_name) → query_signature(aspect='degs')
--
-- {c}_meta already has uid as primary key in practice; add one if missing.
-- We intentionally skip the wide {c}_splice pivot tables — they have
-- thousands of columns and the primary lookup there is by uid.
-- -----------------------------------------------------------------------------

DO $$
DECLARE
    cancers text[] := ARRAY[
        'blca','brca','cesc','coad','esca','gbm','hnsc','kich','kirc','lgg',
        'lihc','luad','lusc','ov','paad','pcpg','prad','read','sarc','skcm',
        'stad','tgct','thca','ucec','gtex'
    ];
    c text;
BEGIN
    FOREACH c IN ARRAY cancers LOOP
        -- _fullsig(gene)
        IF to_regclass(format('public.%I', c || '_fullsig')) IS NOT NULL THEN
            EXECUTE format(
                'CREATE INDEX IF NOT EXISTS idx_%s_fullsig_gene ON %I (gene)',
                c, c || '_fullsig'
            );
            EXECUTE format(
                'CREATE INDEX IF NOT EXISTS idx_%s_fullsig_signame ON %I (signature_name)',
                c, c || '_fullsig'
            );
            EXECUTE format(
                'CREATE INDEX IF NOT EXISTS idx_%s_fullsig_signame_gene ON %I (signature_name, gene)',
                c, c || '_fullsig'
            );
        END IF;

        -- _fulldegene(symbol, signature_name)
        IF to_regclass(format('public.%I', c || '_fulldegene')) IS NOT NULL THEN
            EXECUTE format(
                'CREATE INDEX IF NOT EXISTS idx_%s_fulldegene_symbol ON %I (symbol)',
                c, c || '_fulldegene'
            );
            EXECUTE format(
                'CREATE INDEX IF NOT EXISTS idx_%s_fulldegene_signame ON %I (signature_name)',
                c, c || '_fulldegene'
            );
        END IF;

        -- _meta(uid) — only added if not already the PK
        IF to_regclass(format('public.%I', c || '_meta')) IS NOT NULL THEN
            EXECUTE format(
                'CREATE INDEX IF NOT EXISTS idx_%s_meta_uid ON %I (uid)',
                c, c || '_meta'
            );
        END IF;

        -- _splice(uid) — narrow index on the event id; do NOT touch sample columns
        IF to_regclass(format('public.%I', c || '_splice')) IS NOT NULL THEN
            EXECUTE format(
                'CREATE INDEX IF NOT EXISTS idx_%s_splice_uid ON %I (uid)',
                c, c || '_splice'
            );
        END IF;
    END LOOP;
END $$;


-- -----------------------------------------------------------------------------
-- Reference tables (hs_exon, hs_junc, hs_transcript_annot)
-- -----------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_hs_junc_gene       ON hs_junc(gene);
CREATE INDEX IF NOT EXISTS idx_hs_exon_gene       ON hs_exon(gene);
CREATE INDEX IF NOT EXISTS idx_hs_transcript_gene ON hs_transcript_annot(ensembl_gene_id);


-- -----------------------------------------------------------------------------
-- Update planner statistics so the new indices actually get used
-- -----------------------------------------------------------------------------
\echo '=== ANALYZE ==='
ANALYZE;
\echo '=== Done ==='
