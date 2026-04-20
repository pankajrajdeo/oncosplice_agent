"""OncoSplice Agent — orchestration layer.

User question
    → Deep Agent (planner + built-in write_todos + skills + AGENTS.md memory)
        → 8 deterministic operator tools (primary path)
        → `execute_sql` escape hatch (long-tail only)
    → Answer synthesis
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Optional

from langchain.tools import tool

from .llm import resolve_model
from .models import CANCER_CODES, CANCER_NAMES
from .operators import execute_operator


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Load a project-level .env so credentials live in one place."""
    env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)
    else:
        load_dotenv(env_file, override=False)


_load_dotenv()


_db = None


def _get_db():
    """Lazy-init the DB connection so the package is safe to import."""
    global _db
    if _db is None:
        from langchain_community.utilities import SQLDatabase
        _db = SQLDatabase.from_uri(
            os.environ.get(
                "ONCOSPLICE_DB_URI",
                "postgresql://localhost:5432/oncosplice_db",
            )
        )
    return _db


def _fmt(r) -> str:
    return f"SQL: {r.sql_executed}\nResult: {r.raw_result}"


def _err(msg: str) -> str:
    return f"ERROR: {msg}"


def _db_error(source: str, exc: BaseException, *, sql: Optional[str] = None) -> str:
    """Format a DB-side failure as a tool result the agent can reflect on.

    Returning instead of raising keeps the graph alive so the model can
    adjust its next action (pick a different operator, fix the SQL, look
    up schema, etc.) rather than aborting the whole turn.
    """
    orig = getattr(exc, "orig", None) or exc
    msg = str(orig).strip().splitlines()[0] if str(orig).strip() else repr(exc)
    parts = [f"ERROR ({source}): {type(exc).__name__}: {msg}"]
    if sql:
        compact_sql = " ".join(sql.split())
        if len(compact_sql) > 400:
            compact_sql = compact_sql[:400] + "…"
        parts.append(f"Failed SQL: {compact_sql}")
    parts.append(
        "Reflect on the error and try again: verify table/column names against "
        "the schema skills, prefer an operator tool, and re-check CAST / uid "
        "/ LIKE-escape rules before retrying."
    )
    return "\n".join(parts)


def _run(operation: str, **params) -> str:
    try:
        return _fmt(execute_operator(_get_db(), operation, **params))
    except ValueError as exc:
        # Input validation failure — safe to surface verbatim.
        return _err(f"{operation}: {exc}")
    except Exception as exc:  # noqa: BLE001 — DB/driver errors reflected back to agent
        return _db_error(f"operator {operation}", exc)


# ── 8 consolidated operator tools ────────────────────────────────
# Each tool takes an `aspect` literal that dispatches to one of the
# ~35 SQL templates in operators.py. Consolidating here shrinks the
# tool surface the LLM has to reason about from ~17 flat tools to 8
# entity-centric tools, without losing any coverage.


GeneAspect = Literal[
    "events",         # significant splicing events in a cohort
    "deg",            # differentially expressed gene rows in a cohort
    "survival",       # cross-cohort survival associations
    "by_signature",   # events grouped by NMF signature
    "pan_events",     # events across ALL cohorts (UNION ALL)
    "pan_deg",        # DEGs across ALL cohorts (UNION ALL)
    "exons",          # hs_exon rows for the gene (reference)
    "junctions",      # hs_junc rows for the gene (reference)
    "transcripts",    # hs_transcript_annot rows (reference)
]


@tool(parse_docstring=True)
def query_gene(
    gene: str,
    aspect: GeneAspect,
    cancer: Optional[str] = None,
    prognosis: str = "both",
    exact: bool = False,
    sort_by: str = "hazard",
    pvalue_threshold: float = 0.05,
    limit: int = 25,
) -> str:
    """Everything you can ask about a single gene.

    Dispatches on `aspect`:

    - `events` (cancer req.) — significant splicing events in one cohort.
    - `deg` (cancer req.) — differential expression rows in one cohort.
    - `survival` — survival associations across ALL cohorts.
    - `by_signature` (cancer req.) — events grouped by NMF signature with
      the human-readable cluster annotation.
    - `pan_events` — significant splicing events UNIONed across all TCGA
      cohorts (pan-cancer landscape).
    - `pan_deg` — differential expression UNIONed across all TCGA cohorts.
    - `exons` / `junctions` / `transcripts` — genome reference lookups.
      Resolves an HGNC symbol via `_fullsig` or accepts a bare Ensembl ID.

    Args:
        gene: Gene symbol (e.g. 'TP53') or Ensembl ID for reference aspects.
        aspect: Which slice to return (see above).
        cancer: Cancer code (lowercase, e.g. 'luad'). Required for
            `events`, `deg`, `by_signature`.
        prognosis: For `survival` / `pan_*`: 'poor' (loghr>0), 'good'
            (loghr<0), or 'both'.
        exact: For `survival`: if True, match only UIDs whose gene
            token is exactly this one (TP53 excludes TP53I3 / TP53BP2).
        sort_by: For `survival`: 'hazard', 'cancer', or 'pvalue'.
        pvalue_threshold: adjp / lrtpvalue cutoff (default 0.05).
        limit: Max rows to return (default 25).
    """
    needs_cancer = {"events", "deg", "by_signature"}
    if aspect in needs_cancer and cancer is None:
        return _err(f"`cancer` is required for aspect='{aspect}'.")

    dispatch = {
        "events": ("gene_events", dict(cancer=cancer, gene=gene,
                                        pvalue_threshold=pvalue_threshold,
                                        limit=limit)),
        "deg": ("gene_deg", dict(cancer=cancer, gene=gene,
                                  pvalue_threshold=pvalue_threshold,
                                  limit=limit)),
        "survival": ("gene_survival", dict(gene=gene, prognosis=prognosis,
                                            exact=exact, sort_by=sort_by,
                                            pvalue_threshold=pvalue_threshold,
                                            limit=limit)),
        "by_signature": ("gene_events_by_signature",
                         dict(cancer=cancer, gene=gene,
                              pvalue_threshold=pvalue_threshold)),
        "pan_events": ("pan_events", dict(gene=gene,
                                           pvalue_threshold=pvalue_threshold,
                                           limit=limit)),
        "pan_deg": ("pan_deg", dict(gene=gene,
                                     pvalue_threshold=pvalue_threshold,
                                     limit=limit)),
        "exons": ("gene_exons", dict(gene=gene, limit=limit)),
        "junctions": ("gene_junctions", dict(gene=gene, limit=limit)),
        "transcripts": ("gene_transcripts", dict(gene=gene, limit=limit)),
    }
    if aspect not in dispatch:
        return _err(f"Unknown aspect '{aspect}' for query_gene.")
    op, params = dispatch[aspect]
    return _run(op, **params)


SignatureAspect = Literal[
    "events",         # splicing events defining the signature
    "degs",           # DEGs for the signature
    "genes",          # distinct genes in the signature
    "annotation",     # cluster_annotation row
    "top_samples",    # samples with highest PSI for this signature column
    "mean_psi",       # mean / stddev PSI across the cohort
]


@tool(parse_docstring=True)
def query_signature(
    cancer: str,
    signature_name: str,
    aspect: SignatureAspect,
    pvalue_threshold: float = 0.05,
    limit: int = 25,
) -> str:
    """Everything you can ask about one NMF splicing signature in one cohort.

    Dispatches on `aspect`:

    - `events` — significant splicing events that define the signature.
    - `degs` — differentially expressed genes for the signature.
    - `genes` — distinct gene symbols that appear in `events`.
    - `annotation` — the cluster_annotation row (datagroup,
      biological annotation, sample / event / DEG counts).
    - `top_samples` — patients ranked by this signature's PSI column.
    - `mean_psi` — cohort-level mean & stddev PSI for the signature.

    Args:
        cancer: Cancer code (lowercase, e.g. 'luad').
        signature_name: Signature / cluster name, e.g. 'psi_luad_dt_r1_v8'.
            For `top_samples` and `mean_psi` this must be the actual
            column name in `{cancer}_signature`.
        aspect: Which slice to return.
        pvalue_threshold: adjp cutoff for `events` / `degs`.
        limit: Max rows.
    """
    if aspect in {"events", "degs", "genes"}:
        op = {"events": "signature_events",
              "degs": "signature_degs",
              "genes": "list_genes_in_signature"}[aspect]
        return _run(op, cancer=cancer, signature_name=signature_name,
                    pvalue_threshold=pvalue_threshold, limit=limit)
    if aspect == "annotation":
        return _run("signature_annotation",
                    cancer=cancer, signature_name=signature_name)
    if aspect == "top_samples":
        return _run("signature_top_samples",
                    cancer=cancer, signature_col=signature_name, limit=limit)
    if aspect == "mean_psi":
        return _run("signature_mean_psi",
                    cancer=cancer, signature_col=signature_name)
    return _err(f"Unknown aspect '{aspect}' for query_signature.")


EventAspect = Literal[
    "psi",         # per-sample PSI for this event in one cohort
    "details",     # full _splice row (metadata + coords)
    "survival",    # survival rows for this event across cohorts
    "pancancer",   # supersig rows (cross-cohort representative)
    "gtex",        # GTEx tissue PSI strings
]


@tool(parse_docstring=True)
def query_event(
    event_uid: str,
    aspect: EventAspect,
    cancer: Optional[str] = None,
    limit: int = 1000,
) -> str:
    """Everything you can ask about one splicing event (by its UID).

    Dispatches on `aspect`:

    - `psi` (cancer req.) — per-sample PSI in one cohort, unpivoted via
      `jsonb_each_text` so you never need the sample column names.
    - `details` (cancer req.) — full `{cancer}_splice` metadata row.
    - `survival` — rows from the cross-cancer `survival` table.
    - `pancancer` — representative rows from `supersig` across cohorts.
    - `gtex` — tissue-level PSI strings from the `gtex` table.

    Args:
        event_uid: Full splicing event UID exactly as stored in `_splice.uid` / `_fullsig.uid` / `survival.uid`.
        aspect: Which slice to return.
        cancer: Cancer code (lowercase). Required for `psi` and `details`.
        limit: Max rows. `psi` defaults high because cohorts have many samples.
    """
    if aspect in {"psi", "details"} and cancer is None:
        return _err(f"`cancer` is required for aspect='{aspect}'.")
    dispatch = {
        "psi": ("event_psi", dict(cancer=cancer, event_uid=event_uid, limit=limit)),
        "details": ("event_details", dict(cancer=cancer, event_uid=event_uid)),
        "survival": ("event_survival", dict(event_uid=event_uid, limit=limit)),
        "pancancer": ("event_pancancer", dict(event_uid=event_uid, limit=limit)),
        "gtex": ("event_gtex", dict(event_uid=event_uid, limit=limit)),
    }
    if aspect not in dispatch:
        return _err(f"Unknown aspect '{aspect}' for query_event.")
    op, params = dispatch[aspect]
    return _run(op, **params)


SampleAspect = Literal["metadata", "signature_profile"]


@tool(parse_docstring=True)
def query_sample(
    cancer: str,
    sample_uid: str,
    aspect: SampleAspect,
    limit: int = 50,
) -> str:
    """Everything you can ask about one patient sample (by TCGA barcode).

    Dispatches on `aspect`:

    - `metadata` — the `{cancer}_meta` row (full clinical + molecular metadata).
    - `signature_profile` — the patient's PSI across every NMF signature,
      sorted by PSI descending.

    Args:
        cancer: Cancer code (lowercase).
        sample_uid: TCGA barcode (e.g. 'TCGA-XX-XXXX-01').
        aspect: Which slice to return.
        limit: Max rows for `signature_profile`.
    """
    if aspect == "metadata":
        return _run("sample_metadata", cancer=cancer, sample_uid=sample_uid)
    if aspect == "signature_profile":
        return _run("sample_signature_profile",
                    cancer=cancer, sample_uid=sample_uid, limit=limit)
    return _err(f"Unknown aspect '{aspect}' for query_sample.")


CountKind = Literal[
    "events", "samples", "junctions", "exons",
    "genes", "degs", "signatures",
]


@tool(parse_docstring=True)
def count(kind: CountKind, cancer: Optional[str] = None) -> str:
    """Count rows for an entity. Fast one-liner; use this before heavier queries.

    Args:
        kind: 'events' / 'samples' / 'genes' / 'degs' / 'signatures'
            require a cancer code. 'junctions' / 'exons' are global.
        cancer: Cancer code (lowercase). Required except for junctions/exons.
    """
    if kind in {"junctions", "exons"}:
        op = {"junctions": "count_junctions", "exons": "count_exons"}[kind]
        return _run(op)
    if cancer is None:
        return _err(f"`cancer` is required for count(kind='{kind}').")
    op = {
        "events": "count_splicing_events",
        "samples": "count_samples",
        "genes": "count_genes_in_cohort",
        "degs": "count_degs_in_cohort",
        "signatures": "count_signatures",
    }.get(kind)
    if op is None:
        return _err(f"Unknown count kind '{kind}'.")
    return _run(op, cancer=cancer)


ListKind = Literal[
    "cancers", "subtypes", "signatures", "clusters",
    "event_types", "samples", "tables",
]


@tool(parse_docstring=True)
def list_entities(
    kind: ListKind,
    cancer: Optional[str] = None,
    subtype_field: str = "histological_type",
    limit: int = 100,
) -> str:
    """Enumerate entities of a given kind.

    Kinds (cohort-scoped require `cancer`):

    - `cancers` (global) — all cohorts with cluster + sample counts.
    - `tables` (global) — every public table in the database.
    - `subtypes` — rows of `{cancer}_meta` grouped by `subtype_field`.
    - `signatures` — every `psi_*` column of `{cancer}_signature`.
    - `clusters` — `cluster_annotation` rows for the cohort.
    - `event_types` — distinct `eventannotation` values with counts.
    - `samples` — patient barcodes in `{cancer}_meta`.

    Args:
        kind: Which kind to enumerate (see above).
        cancer: Cancer code (lowercase).
        subtype_field: Only used by kind='subtypes'. One of histological_type / subtype_integrative / immune_subtype.
        limit: Applies to 'samples' only.
    """
    if kind == "cancers":
        return _run("list_cancers")
    if kind == "tables":
        return _run("list_tables")
    if cancer is None:
        return _err(f"`cancer` is required for list_entities(kind='{kind}').")
    if kind == "subtypes":
        return _run("list_subtypes", cancer=cancer, subtype_field=subtype_field)
    if kind == "signatures":
        return _run("list_signatures", cancer=cancer)
    if kind == "clusters":
        return _run("cluster_annotations", cancer=cancer)
    if kind == "event_types":
        return _run("list_event_types", cancer=cancer)
    if kind == "samples":
        return _run("list_samples", cancer=cancer, limit=limit)
    return _err(f"Unknown list kind '{kind}'.")


RankScope = Literal["cohorts", "genes", "events", "signatures", "samples"]
RankMetric = Literal[
    "event_count", "mean_hazard", "hazard", "pvalue", "sample_count", "psi",
]


@tool(parse_docstring=True)
def rank(
    scope: RankScope,
    metric: RankMetric,
    gene: Optional[str] = None,
    cancer: Optional[str] = None,
    event_uid: Optional[str] = None,
    prognosis: str = "both",
    exact: bool = False,
    pvalue_threshold: float = 0.05,
    limit: int = 10,
) -> str:
    """Top-N ranking across one dimension. Dispatches on (scope, metric).

    Supported combinations:

    - scope='cohorts' + metric='event_count' (gene req.) — rank cohorts by
      count of significant events for the gene (uses `survival`).
    - scope='cohorts' + metric='mean_hazard' (gene req.) — rank cohorts by
      mean loghr over the gene's significant events.
    - scope='genes' + metric='event_count' (cancer req.) — rank genes in
      one cohort by distinct significant events.
    - scope='events' + metric='hazard' (cancer req.) — top events by
      |loghr| in one cohort from `survival`.
    - scope='events' + metric='pvalue' (cancer req.) — top events by
      smallest lrtpvalue in one cohort.
    - scope='signatures' + metric='sample_count' (cancer req.) — signature
      clusters ranked by number of patients.
    - scope='samples' + metric='psi' (cancer + event_uid req.) — patients
      with highest PSI for a given event.

    Args:
        scope: Which dimension to rank over.
        metric: Which metric to rank by.
        gene: Gene symbol — required for 'cohorts' scope.
        cancer: Cancer code — required for 'genes' / 'events' /
            'signatures' / 'samples' scopes.
        event_uid: Event UID — required for scope='samples' with metric='psi'.
        prognosis: For cohort rankings: 'poor' / 'good' / 'both'.
        exact: For cohort rankings: exact gene-token match (see query_gene).
        pvalue_threshold: Significance cutoff.
        limit: Top-N (default 10).
    """
    key = (scope, metric)

    if key == ("cohorts", "event_count"):
        if gene is None:
            return _err("`gene` is required for scope='cohorts'.")
        return _run("rank_cohorts_by_gene_events",
                    gene=gene, prognosis=prognosis, exact=exact,
                    pvalue_threshold=pvalue_threshold, limit=limit)
    if key == ("cohorts", "mean_hazard"):
        if gene is None:
            return _err("`gene` is required for scope='cohorts'.")
        return _run("rank_cohorts_by_mean_hazard",
                    gene=gene, prognosis=prognosis, exact=exact,
                    pvalue_threshold=pvalue_threshold, limit=limit)
    if key == ("genes", "event_count"):
        if cancer is None:
            return _err("`cancer` is required for scope='genes'.")
        return _run("rank_genes_by_events_in_cohort",
                    cancer=cancer, pvalue_threshold=pvalue_threshold, limit=limit)
    if key == ("events", "hazard"):
        if cancer is None:
            return _err("`cancer` is required for scope='events'.")
        return _run("rank_events_by_hazard_in_cohort",
                    cancer=cancer, prognosis=prognosis,
                    pvalue_threshold=pvalue_threshold, limit=limit)
    if key == ("events", "pvalue"):
        if cancer is None:
            return _err("`cancer` is required for scope='events'.")
        return _run("rank_events_by_pvalue_in_cohort",
                    cancer=cancer, limit=limit)
    if key == ("signatures", "sample_count"):
        if cancer is None:
            return _err("`cancer` is required for scope='signatures'.")
        return _run("rank_signatures_by_samples", cancer=cancer, limit=limit)
    if key == ("samples", "psi"):
        if cancer is None or event_uid is None:
            return _err("`cancer` and `event_uid` are required for "
                        "scope='samples', metric='psi'.")
        return _run("rank_samples_by_event_psi",
                    cancer=cancer, event_uid=event_uid, limit=limit)
    return _err(f"Unsupported (scope, metric) combo: {key}. See docstring.")


@tool(parse_docstring=True)
def search_annotations(search: str, limit: int = 25) -> str:
    """Free-text search over cluster annotations across every cancer.

    Useful when the user describes a phenotype (e.g. 'HCV positive',
    'proliferation', 'EGFR-mutant') instead of a specific signature ID.

    Args:
        search: Search term. Alphanumerics, space, and ._-/+() allowed.
        limit: Max rows to return.
    """
    return _run("search_annotations", search=search, limit=limit)


# ── Escape hatch ─────────────────────────────────────────────


@tool(parse_docstring=True)
def execute_sql(query: str) -> str:
    """LAST-RESORT raw SQL against the OncoSplice Agent PostgreSQL database.

    Before calling this, confirm none of `query_gene`, `query_signature`,
    `query_event`, `query_sample`, `count`, `list_entities`, `rank`,
    `search_annotations` can answer the question. Load the
    `sql-authoring` skill first — it covers the critical rules below.

    HARD RULES:
    - Single `SELECT` / `WITH` / `EXPLAIN` statement only. Never DML.
    - `CAST(col AS DOUBLE PRECISION)` for text-stored numeric columns
      (`dpsi`, `adjp`, `logfold`, `rawp`, `psi_*`, sample PSIs, CIBERSORT
      scores, `_meta` pathway scores). Do NOT CAST `survival.*` or
      `gtex_fulldegene.logfold` / `.rawp` — those are real numeric.
    - `SELECT *` from a `{cancer}_splice` table is FORBIDDEN
      (thousands of columns). Enumerate columns or unpivot with
      `jsonb_each_text(to_jsonb(t))`.
    - Always end with `LIMIT N`. No un-capped queries.
    - Use `%%` (doubled) for literal `%` in LIKE patterns — the connection
      uses SQLAlchemy parameter-style formatting.

    On failure the error is returned as a string (not raised) so you can
    reflect on it and issue a corrected query in the next turn.

    Args:
        query: A syntactically correct PostgreSQL query obeying the rules above.
    """
    try:
        return _get_db().run(query)
    except Exception as exc:  # noqa: BLE001 — surface to agent, don't kill the turn
        return _db_error("execute_sql", exc, sql=query)


# ── Assembly ─────────────────────────────────────────────────


PRIMARY_TOOLS = [
    query_gene,
    query_signature,
    query_event,
    query_sample,
    count,
    list_entities,
    rank,
    search_annotations,
    execute_sql,
]


_CANCER_ROSTER = "\n".join(
    "  " + "   ".join(
        f"{c}: {CANCER_NAMES[c]}" for c in sorted(CANCER_CODES)[i : i + 4]
    )
    for i in range(0, len(CANCER_CODES), 4)
)

SYSTEM_PROMPT = f"""\
You are OncoSplice Agent — an expert in cancer alternative splicing
genomics built on TCGA and GTEx data.

AVAILABLE COHORTS (24 TCGA cancers + GTEx normal reference):
{_CANCER_ROSTER}

Always use the lowercase code (e.g. 'luad', 'brca') when calling tools.
Map plain-English cancer names to TCGA codes before calling.

Note: `kirp` (Kidney Renal Papillary Cell Carcinoma) exists ONLY in the
cross-cancer `survival` and `cluster_annotation` tables and has no
per-cohort family — do not pass it to per-cohort operators.

You have EIGHT consolidated operator tools plus one escape hatch. Each
operator tool takes an `aspect` / `kind` / (`scope`, `metric`) literal
that dispatches to a validated, parameterised SQL template. Never write
SQL by hand unless none of these tools fit.

ENTITY-CENTRIC OPERATORS
- query_gene(gene, aspect=...)          — per-cohort events/deg/by_signature,
                                           cross-cohort survival, pan-cancer
                                           UNIONs, genome-reference lookups
- query_signature(cancer, signature_name, aspect=...) — events/degs/genes,
                                           annotation, top samples, mean PSI
- query_event(event_uid, aspect=...)    — per-sample PSI, full details,
                                           survival rows, supersig, GTEx
- query_sample(cancer, sample_uid, aspect=...) — meta row, signature profile

DIMENSION OPERATORS
- count(kind=...)                       — fast row counts
- list_entities(kind=...)               — enumerate cohorts, subtypes,
                                           signatures, clusters, event types,
                                           samples, tables
- rank(scope=..., metric=...)           — top-N across cohorts/genes/events/
                                           signatures/samples
- search_annotations(search)            — free-text across cluster labels

ESCAPE HATCH
- execute_sql(query)                    — LAST RESORT. Load the
                                           `sql-authoring` skill first.

WORKFLOW
1. For database questions, pick the most specific operator above.
2. For multi-step analyses, use `write_todos` to plan before firing tools.
3. Synthesise a concise answer quoting actual numbers. Reference the SQL
   or the operator used.
4. Only reach for `execute_sql` if you have verified that none of the
   operator aspects cover the question.

SKILLS (load with read_file when you need schema detail)
- skills/schema-per-cancer/SKILL.md     — the 5-table family
- skills/schema-global/SKILL.md         — cross-cancer & reference tables
- skills/sql-authoring/SKILL.md         — REQUIRED before any execute_sql

ERROR HANDLING
Tool results starting with `ERROR ` (validation) or `ERROR (…)` (DB/SQL
failure) are surfaced back to you instead of aborting. When you see one:
1. Read the error carefully — bad column, bad cast, unknown cancer, etc.
2. Consult the relevant schema skill (`schema-per-cancer` / `schema-global`)
   to verify actual column names.
3. Prefer switching to an operator tool before retrying raw SQL.
4. If retrying `execute_sql`, fix the specific cause (e.g. join to get the
   missing column, add CAST, switch tables). Don't rerun the same query.

DO NOT
- Write SQL on the primary path — use the operators.
- Invent data — only report what the tools return.
- Call per-cohort operators with `cancer='kirp'`.
- Retry a failed `execute_sql` without changing it based on the error.
"""


def create_agent(**kwargs):
    """Create and return the OncoSplice Agent.

    Uses ``FilesystemBackend`` rooted at the project directory so
    ``AGENTS.md`` and ``skills/`` are loaded from disk. Without it, the
    default ``StateBackend`` would silently start with no skills and no
    memory.
    """
    from deepagents import create_deep_agent
    from deepagents.backends import FilesystemBackend
    from langgraph.checkpoint.memory import InMemorySaver

    skills_dir = str(PROJECT_ROOT / "skills") + "/"
    agents_md = str(PROJECT_ROOT / "AGENTS.md")

    defaults = dict(
        model=resolve_model(),
        tools=PRIMARY_TOOLS,
        system_prompt=SYSTEM_PROMPT,
        backend=FilesystemBackend(root_dir=str(PROJECT_ROOT)),
        memory=[agents_md],
        skills=[skills_dir],
        checkpointer=InMemorySaver(),
    )
    defaults.update(kwargs)
    return create_deep_agent(**defaults)
