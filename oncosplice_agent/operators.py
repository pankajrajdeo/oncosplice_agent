"""Deterministic SQL operators for the OncoSplice Agent database.

Each operator validates its inputs against whitelists / safe regexes,
interpolates them into a fixed SQL template, and executes via the
supplied ``SQLDatabase``. No LLM ever writes SQL on this path.
"""
from __future__ import annotations

import ast
import re
from typing import Optional

from .models import CANCER_CODES, SUBTYPE_FIELDS, StepResult


_SAFE_IDENTIFIER = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*$")
_SAFE_GENE = re.compile(r"^[A-Za-z0-9\-_.]+$")
_SAFE_EVENT_UID = re.compile(r"^[A-Za-z0-9:|._\-]+$")
_SAFE_SEARCH = re.compile(r"^[A-Za-z0-9 _.\-/+()]+$")
_SAFE_SAMPLE_UID = re.compile(r"^[A-Za-z0-9\-_.]+$")


class UnsafeInputError(ValueError):
    pass


def _validate_cancer(cancer: str) -> str:
    cancer = cancer.strip().lower()
    if cancer not in CANCER_CODES:
        raise UnsafeInputError(
            f"Unknown cancer code: '{cancer}'. "
            f"Valid: {', '.join(sorted(CANCER_CODES))}"
        )
    return cancer


def _validate_gene(gene: str) -> str:
    gene = gene.strip().upper()
    if not _SAFE_GENE.match(gene):
        raise UnsafeInputError(f"Invalid gene symbol: '{gene}'")
    return gene


def _validate_event_uid(uid: str) -> str:
    uid = uid.strip()
    if not _SAFE_EVENT_UID.match(uid):
        raise UnsafeInputError(f"Invalid event UID: '{uid}'")
    return uid


def _validate_sample_uid(uid: str) -> str:
    uid = uid.strip()
    if not _SAFE_SAMPLE_UID.match(uid):
        raise UnsafeInputError(f"Invalid sample UID: '{uid}'")
    return uid


def _validate_search(term: str) -> str:
    term = term.strip()
    if not term or not _SAFE_SEARCH.match(term):
        raise UnsafeInputError(
            f"Invalid search term: '{term}'. Allowed chars: alnum, space, ._-/+()"
        )
    return term


def _validate_subtype_field(field: str) -> str:
    field = field.strip().lower()
    if field not in SUBTYPE_FIELDS:
        raise UnsafeInputError(
            f"Invalid subtype field: '{field}'. "
            f"Valid: {', '.join(sorted(SUBTYPE_FIELDS))}"
        )
    return field


def _validate_identifier(value: str, label: str) -> str:
    value = value.strip()
    if not _SAFE_IDENTIFIER.match(value):
        raise UnsafeInputError(f"Invalid {label}: '{value}'")
    return value


def _build_prognosis_filter(prognosis: Optional[str]) -> str:
    if prognosis == "poor":
        return "AND loghr > 0"
    if prognosis == "good":
        return "AND loghr < 0"
    return ""


def _build_gene_match(gene: str, exact: bool) -> str:
    """WHERE-fragment for matching a gene against `survival.uid`.

    `survival.uid` stores splicing-event IDs like ``GENE:ENSG...:COORDS``.
    exact=False → substring match (also matches TP53I3, TP53BP2, ...).
    exact=True  → anchored match on `(^|:)GENE:` — TP53 does NOT match TP53I3.
    """
    if exact:
        return f"uid ~ '(^|:){gene}:'"
    return f"uid LIKE '%%{gene}%%'"


def _validate(**params) -> dict:
    out = dict(params)
    if out.get("cancer") is not None:
        out["cancer"] = _validate_cancer(out["cancer"])
        out["cancer_upper"] = out["cancer"].upper()
    if out.get("gene") is not None:
        out["gene"] = _validate_gene(out["gene"])
    if out.get("event_uid") is not None:
        out["event_uid"] = _validate_event_uid(out["event_uid"])
    if out.get("sample_uid") is not None:
        out["sample_uid"] = _validate_sample_uid(out["sample_uid"])
    if out.get("search") is not None:
        out["search"] = _validate_search(out["search"])
    if out.get("subtype_field") is not None:
        out["subtype_field"] = _validate_subtype_field(out["subtype_field"])
    if out.get("signature_name") is not None:
        out["signature_name"] = _validate_identifier(
            out["signature_name"], "signature_name"
        )
    if out.get("signature_col") is not None:
        out["signature_col"] = _validate_identifier(
            out["signature_col"], "signature_col"
        )
    if out.get("prognosis") is not None:
        out["prognosis"] = out["prognosis"].strip().lower()
        if out["prognosis"] not in {"poor", "good", "both"}:
            raise UnsafeInputError(
                f"Invalid prognosis: '{out['prognosis']}'. "
                "Must be 'poor', 'good', or 'both'."
            )
    if out.get("sort_by") is not None:
        out["sort_by"] = out["sort_by"].strip().lower()
        if out["sort_by"] not in {"hazard", "cancer", "pvalue"}:
            raise UnsafeInputError(
                f"Invalid sort_by: '{out['sort_by']}'. "
                "Must be 'hazard', 'cancer', or 'pvalue'."
            )
    if "pvalue_threshold" in out:
        out["pvalue_threshold"] = float(out["pvalue_threshold"])
    if "limit" in out:
        out["limit"] = int(out["limit"])
    if "exact" in out:
        out["exact"] = bool(out["exact"])
    return out


# ── SQL templates ─────────────────────────────────────────────
# Every interpolated identifier comes from a validated whitelist or a
# safe regex, so `.format()` here is injection-safe.

_TEMPLATES: dict[str, str] = {
    # ── counts ──
    "count_splicing_events": "SELECT COUNT(*) AS total_events FROM {cancer}_splice",
    "count_junctions": "SELECT COUNT(*) AS total_junctions FROM hs_junc",
    "count_exons": "SELECT COUNT(*) AS total_exons FROM hs_exon",
    "count_samples": "SELECT COUNT(*) AS total_samples FROM {cancer}_meta",
    "count_genes_in_cohort": """
        SELECT COUNT(DISTINCT gene) AS distinct_genes
        FROM {cancer}_fullsig
    """,
    "count_degs_in_cohort": """
        SELECT COUNT(DISTINCT symbol) AS distinct_degs
        FROM {cancer}_fulldegene
    """,
    "count_signatures": """
        SELECT COUNT(*) AS num_signatures
        FROM cluster_annotation
        WHERE cancer = '{cancer_upper}'
    """,

    # ── listings ──
    "list_cancers": """
        SELECT cancer, COUNT(*) AS num_clusters,
               SUM(samples) AS total_samples
        FROM cluster_annotation
        GROUP BY cancer ORDER BY cancer
    """,
    "list_subtypes": """
        SELECT {subtype_field}, COUNT(*) AS n
        FROM {cancer}_meta
        GROUP BY {subtype_field}
        ORDER BY n DESC
    """,
    "list_signatures": """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_name = '{cancer}_signature'
          AND column_name LIKE 'psi_%%'
        ORDER BY column_name
    """,
    "list_genes_in_signature": """
        SELECT DISTINCT gene
        FROM {cancer}_fullsig
        WHERE signature_name = '{signature_name}'
        ORDER BY gene
    """,
    "list_event_types": """
        SELECT eventannotation, COUNT(*) AS n
        FROM {cancer}_splice
        WHERE eventannotation IS NOT NULL
        GROUP BY eventannotation
        ORDER BY n DESC
    """,
    "list_samples": """
        SELECT uid AS sample_id, histological_type
        FROM {cancer}_meta
        ORDER BY uid
        LIMIT {limit}
    """,
    "list_tables": """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'public'
        ORDER BY table_name
    """,
    "cluster_annotations": """
        SELECT original, datagroup, annotation, ases, degs, samples
        FROM cluster_annotation
        WHERE cancer = '{cancer_upper}'
        ORDER BY samples DESC
    """,

    # ── gene-centric ──
    "gene_events": """
        SELECT gene, uid, eventannotation,
               CAST(dpsi AS DOUBLE PRECISION) AS delta_psi,
               CAST(adjp AS DOUBLE PRECISION) AS adj_pvalue,
               proteinpredictions
        FROM {cancer}_fullsig
        WHERE gene = '{gene}'
          AND CAST(adjp AS DOUBLE PRECISION) < {pvalue_threshold}
        ORDER BY adj_pvalue
        LIMIT {limit}
    """,
    "gene_deg": """
        SELECT symbol, signature_name,
               CAST(logfold AS DOUBLE PRECISION) AS log_fold_change,
               CAST(adjp AS DOUBLE PRECISION) AS adj_pvalue
        FROM {cancer}_fulldegene
        WHERE symbol = '{gene}'
          AND CAST(adjp AS DOUBLE PRECISION) < {pvalue_threshold}
        ORDER BY adj_pvalue
        LIMIT {limit}
    """,
    "gene_events_by_signature": """
        SELECT f.signature_name,
               ca.annotation,
               COUNT(DISTINCT f.uid) AS event_count
        FROM {cancer}_fullsig f
        LEFT JOIN cluster_annotation ca
          ON ca.cancer = '{cancer_upper}'
         AND ca.original = f.signature_name
        WHERE f.gene = '{gene}'
          AND CAST(f.adjp AS DOUBLE PRECISION) < {pvalue_threshold}
        GROUP BY f.signature_name, ca.annotation
        ORDER BY event_count DESC
    """,
    "gene_survival": """
        SELECT cancer, uid, eventannotation,
               lrtpvalue, loghr, zscore,
               CASE WHEN loghr > 0 THEN 'POOR' ELSE 'GOOD' END AS prognosis
        FROM survival
        WHERE {gene_match}
          AND lrtpvalue < {pvalue_threshold}
          {prognosis_filter}
        ORDER BY {sort_expr}
        LIMIT {limit}
    """,
    # Structural reference — gene column in hs_exon/hs_junc stores Ensembl
    # IDs, so we resolve an HGNC symbol via any _fullsig row and accept a
    # bare Ensembl ID (ENSG...) as a passthrough.
    "gene_exons": """
        SELECT gene AS ensembl_gene_id,
               exon_id, chromosome, strand,
               exon_region_start_s_ AS region_start,
               exon_region_stop_s_  AS region_stop,
               constitutive_call
        FROM hs_exon
        WHERE gene = '{gene}'
           OR gene = (
                SELECT split_part(uid, ':', 2)
                FROM luad_fullsig WHERE gene = '{gene}'
                UNION ALL
                SELECT split_part(uid, ':', 2)
                FROM brca_fullsig WHERE gene = '{gene}'
                LIMIT 1
           )
        ORDER BY exon_region_start_s_::double precision NULLS LAST
        LIMIT {limit}
    """,
    "gene_junctions": """
        SELECT gene AS ensembl_gene_id,
               junction_id, chromosome, strand,
               exon_region_start_s_ AS region_start,
               exon_region_stop_s_  AS region_stop
        FROM hs_junc
        WHERE gene = '{gene}'
           OR gene = (
                SELECT split_part(uid, ':', 2)
                FROM luad_fullsig WHERE gene = '{gene}'
                UNION ALL
                SELECT split_part(uid, ':', 2)
                FROM brca_fullsig WHERE gene = '{gene}'
                LIMIT 1
           )
        ORDER BY exon_region_start_s_::double precision NULLS LAST
        LIMIT {limit}
    """,
    "gene_transcripts": """
        SELECT ensembl_gene_id, ensembl_transcript_id, ensembl_exon_id,
               chromosome, strand,
               exon_start__bp_ AS exon_start,
               exon_end__bp_   AS exon_end,
               constitutive_exon
        FROM hs_transcript_annot
        WHERE ensembl_gene_id = '{gene}'
           OR ensembl_gene_id = (
                SELECT split_part(uid, ':', 2)
                FROM luad_fullsig WHERE gene = '{gene}'
                UNION ALL
                SELECT split_part(uid, ':', 2)
                FROM brca_fullsig WHERE gene = '{gene}'
                LIMIT 1
           )
        ORDER BY ensembl_transcript_id, exon_start__bp_::double precision NULLS LAST
        LIMIT {limit}
    """,

    # ── signature-centric ──
    "signature_events": """
        SELECT gene, uid, eventannotation,
               CAST(dpsi AS DOUBLE PRECISION) AS delta_psi,
               CAST(adjp AS DOUBLE PRECISION) AS adj_pvalue
        FROM {cancer}_fullsig
        WHERE signature_name = '{signature_name}'
          AND CAST(adjp AS DOUBLE PRECISION) < {pvalue_threshold}
        ORDER BY adj_pvalue
        LIMIT {limit}
    """,
    "signature_degs": """
        SELECT symbol,
               CAST(logfold AS DOUBLE PRECISION) AS log_fold_change,
               CAST(adjp AS DOUBLE PRECISION) AS adj_pvalue
        FROM {cancer}_fulldegene
        WHERE signature_name = '{signature_name}'
          AND CAST(adjp AS DOUBLE PRECISION) < {pvalue_threshold}
        ORDER BY adj_pvalue
        LIMIT {limit}
    """,
    "signature_annotation": """
        SELECT cancer, original, datagroup, annotation,
               ases, degs, samples
        FROM cluster_annotation
        WHERE cancer = '{cancer_upper}'
          AND original = '{signature_name}'
    """,
    "signature_top_samples": """
        SELECT uid AS sample_id,
               CAST({signature_col} AS DOUBLE PRECISION) AS psi
        FROM {cancer}_signature
        WHERE {signature_col} IS NOT NULL AND {signature_col} <> ''
        ORDER BY psi DESC
        LIMIT {limit}
    """,
    "signature_mean_psi": """
        SELECT AVG(CAST({signature_col} AS DOUBLE PRECISION)) AS mean_psi,
               STDDEV(CAST({signature_col} AS DOUBLE PRECISION)) AS stddev_psi,
               COUNT(*) FILTER (WHERE {signature_col} IS NOT NULL AND {signature_col} <> '') AS n_samples
        FROM {cancer}_signature
    """,

    # ── event-centric ──
    # Per-sample PSI for a single event, unpivoted via jsonb_each_text so
    # we don't have to know the hundreds of sample column names up front.
    "event_psi": """
        SELECT key AS sample_id, value AS psi
        FROM {cancer}_splice t, jsonb_each_text(to_jsonb(t))
        WHERE t.uid = '{event_uid}'
          AND key NOT IN ('symbol','description','examined_junction',
                          'background_major_junction','altexons',
                          'proteinpredictions','dpsi','clusterid','uid',
                          'pancanceruid','chromosome','coord1','coord2',
                          'coord3','coord4','eventannotation')
          AND value IS NOT NULL AND value <> ''
        ORDER BY sample_id
        LIMIT {limit}
    """,
    "event_details": """
        SELECT uid, symbol, description, eventannotation,
               examined_junction, background_major_junction, altexons,
               proteinpredictions, pancanceruid,
               chromosome, coord1, coord2, coord3, coord4,
               CAST(dpsi AS DOUBLE PRECISION) AS overall_dpsi
        FROM {cancer}_splice
        WHERE uid = '{event_uid}'
        LIMIT 1
    """,
    "event_survival": """
        SELECT cancer, eventannotation, lrtpvalue, loghr, zscore,
               CASE WHEN loghr > 0 THEN 'POOR' ELSE 'GOOD' END AS prognosis
        FROM survival
        WHERE uid = '{event_uid}'
        ORDER BY lrtpvalue
        LIMIT {limit}
    """,
    "event_pancancer": """
        SELECT cancer_name, signature_name, event_direction,
               firstjunc, clusterid, eventannotation
        FROM supersig
        WHERE uid = '{event_uid}'
        LIMIT {limit}
    """,
    "event_gtex": """
        SELECT key AS tissue, value AS psi_values
        FROM gtex t, jsonb_each_text(to_jsonb(t))
        WHERE t.uid = '{event_uid}'
          AND key <> 'uid'
          AND value IS NOT NULL AND value <> ''
        ORDER BY tissue
        LIMIT {limit}
    """,

    # ── sample-centric ──
    "sample_metadata": """
        SELECT *
        FROM {cancer}_meta
        WHERE uid = '{sample_uid}'
        LIMIT 1
    """,
    "sample_signature_profile": """
        SELECT key AS signature_name, value AS psi
        FROM {cancer}_signature t, jsonb_each_text(to_jsonb(t))
        WHERE t.uid = '{sample_uid}'
          AND key <> 'uid'
          AND value IS NOT NULL AND value <> ''
        ORDER BY CAST(value AS DOUBLE PRECISION) DESC
        LIMIT {limit}
    """,

    # ── search ──
    "search_annotations": """
        SELECT cancer, original, datagroup, annotation,
               ases, degs, samples
        FROM cluster_annotation
        WHERE annotation ILIKE '%%{search}%%'
           OR datagroup  ILIKE '%%{search}%%'
        ORDER BY samples DESC
        LIMIT {limit}
    """,

    # ── ranking ──
    "rank_cohorts_by_gene_events": """
        SELECT cancer, COUNT(*) AS event_count
        FROM survival
        WHERE {gene_match}
          AND lrtpvalue < {pvalue_threshold}
          {prognosis_filter}
        GROUP BY cancer
        ORDER BY event_count DESC
        LIMIT {limit}
    """,
    "rank_cohorts_by_mean_hazard": """
        SELECT cancer,
               AVG(loghr) AS mean_loghr,
               COUNT(*) AS n_events
        FROM survival
        WHERE {gene_match}
          AND lrtpvalue < {pvalue_threshold}
          {prognosis_filter}
        GROUP BY cancer
        HAVING COUNT(*) >= 3
        ORDER BY mean_loghr DESC
        LIMIT {limit}
    """,
    "rank_genes_by_events_in_cohort": """
        SELECT gene, COUNT(DISTINCT uid) AS event_count
        FROM {cancer}_fullsig
        WHERE CAST(adjp AS DOUBLE PRECISION) < {pvalue_threshold}
        GROUP BY gene
        ORDER BY event_count DESC
        LIMIT {limit}
    """,
    "rank_events_by_hazard_in_cohort": """
        SELECT uid, eventannotation, lrtpvalue, loghr, zscore,
               CASE WHEN loghr > 0 THEN 'POOR' ELSE 'GOOD' END AS prognosis
        FROM survival
        WHERE cancer = '{cancer_upper}'
          AND lrtpvalue < {pvalue_threshold}
          {prognosis_filter}
        ORDER BY ABS(loghr) DESC
        LIMIT {limit}
    """,
    "rank_events_by_pvalue_in_cohort": """
        SELECT uid, eventannotation, lrtpvalue, loghr, zscore
        FROM survival
        WHERE cancer = '{cancer_upper}'
        ORDER BY lrtpvalue ASC
        LIMIT {limit}
    """,
    "rank_signatures_by_samples": """
        SELECT original, datagroup, annotation, ases, degs, samples
        FROM cluster_annotation
        WHERE cancer = '{cancer_upper}'
        ORDER BY samples DESC
        LIMIT {limit}
    """,
    "rank_samples_by_event_psi": """
        SELECT key AS sample_id,
               CAST(value AS DOUBLE PRECISION) AS psi
        FROM {cancer}_splice t, jsonb_each_text(to_jsonb(t))
        WHERE t.uid = '{event_uid}'
          AND key NOT IN ('symbol','description','examined_junction',
                          'background_major_junction','altexons',
                          'proteinpredictions','dpsi','clusterid','uid',
                          'pancanceruid','chromosome','coord1','coord2',
                          'coord3','coord4','eventannotation')
          AND value ~ '^-?[0-9.]+$'
        ORDER BY psi DESC
        LIMIT {limit}
    """,
}


# ── Pan-cancer UNION builders ───────────────────────────────────
# These operations (pan_events, pan_deg) are built by stitching a
# per-cohort core together with UNION ALL across every available cohort.
# Keeping the stitching out of _TEMPLATES lets each cohort share the same
# validated interpolation path.

_PAN_EVENTS_CORE = """
    SELECT '{cancer}' AS cancer, gene, uid, eventannotation,
           CAST(dpsi AS DOUBLE PRECISION) AS delta_psi,
           CAST(adjp AS DOUBLE PRECISION) AS adj_pvalue
    FROM {cancer}_fullsig
    WHERE gene = '{gene}'
      AND CAST(adjp AS DOUBLE PRECISION) < {pvalue_threshold}
"""

_PAN_DEG_CORE = """
    SELECT '{cancer}' AS cancer, symbol, signature_name,
           CAST(logfold AS DOUBLE PRECISION) AS log_fold_change,
           CAST(adjp AS DOUBLE PRECISION) AS adj_pvalue
    FROM {cancer}_fulldegene
    WHERE symbol = '{gene}'
      AND CAST(adjp AS DOUBLE PRECISION) < {pvalue_threshold}
"""

# TCGA cohorts only (exclude gtex — questions about "all cancers" don't
# want normal tissue mixed in).
_TCGA_COHORTS = tuple(sorted(CANCER_CODES - {"gtex"}))


def _build_pan_sql(core: str, outer_order: str, params: dict) -> str:
    pieces = []
    for c in _TCGA_COHORTS:
        pieces.append("(" + core.format(
            cancer=c, cancer_upper=c.upper(),
            gene=params["gene"], pvalue_threshold=params["pvalue_threshold"],
        ).strip() + ")")
    union = " UNION ALL ".join(pieces)
    return (
        f"SELECT * FROM ({union}) AS pan\n"
        f"ORDER BY {outer_order}\n"
        f"LIMIT {int(params['limit'])}"
    )


_SORT_EXPR = {
    "hazard": "loghr DESC",
    "cancer": "cancer, loghr DESC",
    "pvalue": "lrtpvalue ASC",
}


def build_sql(operation: str, **params) -> str:
    params.setdefault("subtype_field", "histological_type")
    params.setdefault("pvalue_threshold", 0.05)
    params.setdefault("limit", 25)
    params.setdefault("prognosis", "both")
    params.setdefault("exact", False)
    params.setdefault("sort_by", "hazard")

    params = _validate(**params)

    # Pan-cancer UNION ops are built dynamically from a per-cohort core.
    if operation == "pan_events":
        return _build_pan_sql(_PAN_EVENTS_CORE, "adj_pvalue", params)
    if operation == "pan_deg":
        return _build_pan_sql(_PAN_DEG_CORE, "adj_pvalue", params)

    template = _TEMPLATES[operation]

    params["prognosis_filter"] = _build_prognosis_filter(params.get("prognosis"))
    if params.get("gene") is not None:
        params["gene_match"] = _build_gene_match(params["gene"], params["exact"])
    params["sort_expr"] = _SORT_EXPR[params.get("sort_by", "hazard")]

    return template.format(**params).strip()


def execute_operator(db, operation: str, **params) -> StepResult:
    try:
        sql = build_sql(operation, **params)
    except (UnsafeInputError, KeyError) as e:
        return StepResult(
            operation=operation,
            sql_executed=f"-- VALIDATION ERROR: {e}",
            raw_result=f"ERROR: {e}",
        )

    try:
        raw = db.run(sql)
    except Exception as e:
        return StepResult(
            operation=operation,
            sql_executed=sql,
            raw_result=f"ERROR: {e}",
        )

    try:
        rows = ast.literal_eval(raw)
        row_count = len(rows) if isinstance(rows, list) else 1
    except (ValueError, SyntaxError):
        lines = [ln for ln in raw.strip().split("\n") if ln.strip()]
        row_count = max(0, len(lines) - 1)

    return StepResult(
        operation=operation,
        sql_executed=sql,
        raw_result=raw,
        row_count=row_count,
    )
