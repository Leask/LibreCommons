import asyncio
import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from typing import List, Optional

from lib.embedding import text_encode
from lib.db import execute_query
from lib.document import chunk, normalize_standard_document_id
from lib.expiring_locks import AsyncExpiringLockMap
from lib.markdown_queue import (
    markdown_priority_item_from_identifier,
    request_markdown_priority_soon,
)
from lib.reranker import get_rerank_input_limit, rerank
from lib.retrieval import (
    cached_public_markdown_preview_url,
    generate_markdown_preview,
    HYBRID_BM25_WEIGHT,
    HYBRID_VECTOR_CONF_FULL_DISTANCE,
    HYBRID_VECTOR_CONF_ZERO_DISTANCE,
    normalize_tool_end_date,
    normalize_tool_start_date,
    normalize_topic_items,
    parse_identifier,
    topic_query_text,
)
from lib.db import index_name, table_name
from lib.sql import (
    build_delete_stale_document_chunks_sql,
    build_get_chunk_readiness_stats_sql,
    build_replace_document_chunks_sql,
    build_sys_chunks_storage_statements,
    build_upsert_document_chunk_sql,
    query_hybrid_chunks_in_document,
)


logger = logging.getLogger(__name__)
DOCUMENT_CHUNKS_TABLE = table_name('sys_chunks')
DOCUMENT_CHUNK_BM25_INDEX = index_name('sys_chunks__content__bm25_idx')
CHUNK_EMBED_CONCURRENCY = max(
    1,
    int(os.getenv('DOCUMENT_CHUNK_EMBED_CONCURRENCY', '16')),
)
MARKDOWN_PATTERN = re.compile(r'MARKDOWN:\s*([A-Za-z][A-Za-z0-9_-]*:[^\s]+)')
MARKDOWN_EXPAND_ERROR = (
    "Sorry, I can't retrieve the paper content right now. Please try again later."
)

_chunk_ready_locks = AsyncExpiringLockMap(ttl_seconds=3600.0)
_chunk_storage_ready = False
_chunk_storage_lock = asyncio.Lock()


def _has_value(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


def _merge_unique_values(*values) -> list:
    merged: list = []
    seen: set[str] = set()
    for value in values:
        candidates = value if isinstance(value, (list, tuple, set)) else [value]
        for candidate in candidates:
            if not _has_value(candidate):
                continue
            key = str(candidate).casefold()
            if key in seen:
                continue
            seen.add(key)
            merged.append(candidate)
    return merged


def _merge_numeric_value(current, incoming):
    if isinstance(current, bool) or isinstance(incoming, bool):
        return incoming if _has_value(incoming) else current
    if isinstance(current, (int, float)) and isinstance(incoming, (int, float)):
        return max(current, incoming)
    return incoming if _has_value(incoming) else current


def _clean_extended_meta(extended: dict | None) -> dict:
    if not isinstance(extended, dict):
        return {}
    return {
        key: value
        for key, value in extended.items()
        if key not in {'id', '_id'}
    }


def _merge_document_meta_by_priority(
    preferred: dict | None,
    fallback: dict | None,
    *,
    doi: str,
) -> dict | None:
    if not preferred and not fallback:
        return None
    if not preferred:
        merged = dict(fallback or {})
        merged['doi'] = doi
        return merged

    merged = dict(fallback or {})
    list_fields = {'authors', 'organizations', 'categories'}
    preferred_extended = _clean_extended_meta(preferred.get('extended'))
    fallback_extended = _clean_extended_meta(
        (fallback or {}).get('extended')
    )

    for key, value in preferred.items():
        if key == 'extended':
            continue
        if key in list_fields:
            merged[key] = _merge_unique_values(value, merged.get(key))
            continue
        if (
            key in merged
            and isinstance(value, (int, float))
            and isinstance(merged[key], (int, float))
        ):
            merged[key] = _merge_numeric_value(merged[key], value)
            continue
        if _has_value(value) or key not in merged:
            merged[key] = value

    for key in list_fields:
        if key not in merged:
            merged[key] = _merge_unique_values(
                preferred.get(key),
                (fallback or {}).get(key),
            )

    extended = dict(fallback_extended)
    for key, value in preferred_extended.items():
        if (
            key in extended
            and isinstance(value, (int, float))
            and isinstance(extended[key], (int, float))
        ):
            extended[key] = _merge_numeric_value(extended[key], value)
            continue
        if _has_value(value) or key not in extended:
            extended[key] = value
    if fallback:
        extended.setdefault('pubmed_id', fallback.get('id'))
    extended.setdefault('arxiv_id', preferred.get('id'))
    merged['extended'] = extended
    merged['doi'] = doi
    return merged


async def _get_source_meta_by_doi(
    doi: str,
) -> tuple[dict | None, dict | None]:
    results = await asyncio.gather(
        get_arxiv_paper_info_by_id(f'doi:{doi}'),
        get_pubmed_article_info_by_id(f'doi:{doi}'),
        return_exceptions=True,
    )
    errors = [result for result in results if isinstance(result, Exception)]
    arxiv_record = None if isinstance(results[0], Exception) else results[0]
    pubmed_record = None if isinstance(results[1], Exception) else results[1]

    for error in errors:
        logger.warning('DOI source lookup failed for %s: %s', doi, error)
    if not arxiv_record and not pubmed_record and errors:
        raise errors[0]
    return arxiv_record, pubmed_record


async def _get_meta_by_doi(doi: str) -> dict | None:
    arxiv_record, pubmed_record = await _get_source_meta_by_doi(doi)
    _request_meta_markdown_priority(arxiv_record, pubmed_record)
    preferred = arxiv_record or pubmed_record
    fallback = pubmed_record if arxiv_record else None
    return _merge_document_meta_by_priority(
        preferred,
        fallback,
        doi=doi,
    )


def _request_meta_markdown_priority(*records: dict | None) -> None:
    items = []
    for record in records:
        if not record:
            continue
        item = markdown_priority_item_from_identifier(
            record.get('id'),
            priority=0,
        )
        if item is not None:
            items.append(item)
    request_markdown_priority_soon(items)


async def _get_markdown_by_doi(
    doi: str,
    *,
    return_content: bool = False,
    fast: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    arxiv_record, pubmed_record = await _get_source_meta_by_doi(doi)
    candidates = []
    if arxiv_record:
        candidates.append(('arxiv', arxiv_record['id']))
    if pubmed_record:
        candidates.append(('pubmed', pubmed_record['id']))

    for source, identifier in candidates:
        if source == 'arxiv':
            url, markdown = await get_arxiv_markdown_content(
                identifier,
                return_content=return_content,
                fast=fast,
            )
        else:
            url, markdown = await get_pubmed_markdown_content(
                identifier,
                return_content=return_content,
                fast=fast,
            )
        if url or markdown:
            return url, markdown
    return None, None


from lib.arxiv import (  # noqa: E402
    assert_categories,
    QueryConfigurationArxiv,
    get_arxiv_knowledge_cutoff_date,
    get_arxiv_markdown_content,
    get_arxiv_paper_info_by_id,
    query_arxiv,
)
from lib.cutoff import normalize_knowledge_cutoffs  # noqa: E402
from lib.github_repo import (  # noqa: E402
    GITHUB_CHUNKS_NOT_READY_MESSAGE,
    QueryConfigurationGitHub,
    get_github_document_chunk_readiness,
    get_github_document_meta_by_id,
    get_github_markdown_content,
    count_github_documents_needing_chunks,
    query_github_documents,
)
from lib.policy import (  # noqa: E402
    PolicyJurisdiction,
    QueryConfigurationPolicy,
    get_policy_markdown_content,
    get_policy_meta_by_id,
    get_policy_knowledge_cutoff_dates,
    query_policy,
    query_policy_chunks_in_document,
)
from lib.pubmed import (  # noqa: E402
    QueryConfigurationPubMed,
    get_pubmed_article_info_by_id,
    get_pubmed_knowledge_cutoff_date,
    get_pubmed_markdown_content,
    normalize_categories as normalize_pubmed_categories,
    query_pubmed,
)


_ARXIV_CATEGORY_GUIDE = """

Available arXiv category IDs for the `categories` hard filter:

{
    "Computer Science": {
        "cs.AI": "Artificial Intelligence",
        "cs.AR": "Hardware Architecture",
        "cs.CC": "Computational Complexity",
        "cs.CE": "Computational Engineering, Finance, and Science",
        "cs.CG": "Computational Geometry",
        "cs.CL": "Computation and Language",
        "cs.CR": "Cryptography and Security",
        "cs.CV": "Computer Vision and Pattern Recognition",
        "cs.CY": "Computers and Society",
        "cs.DB": "Databases",
        "cs.DC": "Distributed, Parallel, and Cluster Computing",
        "cs.DL": "Digital Libraries",
        "cs.DM": "Discrete Mathematics",
        "cs.DS": "Data Structures and Algorithms",
        "cs.ET": "Emerging Technologies",
        "cs.FL": "Formal Languages and Automata Theory",
        "cs.GL": "General Literature",
        "cs.GR": "Graphics",
        "cs.GT": "Computer Science and Game Theory",
        "cs.HC": "Human-Computer Interaction",
        "cs.IR": "Information Retrieval",
        "cs.IT": "Information Theory",
        "cs.LG": "Machine Learning",
        "cs.LO": "Logic in Computer Science",
        "cs.MA": "Multiagent Systems",
        "cs.MM": "Multimedia",
        "cs.MS": "Mathematical Software",
        "cs.NA": "Numerical Analysis",
        "cs.NE": "Neural and Evolutionary Computing",
        "cs.NI": "Networking and Internet Architecture",
        "cs.OH": "Other Computer Science",
        "cs.OS": "Operating Systems",
        "cs.PF": "Performance",
        "cs.PL": "Programming Languages",
        "cs.RO": "Robotics",
        "cs.SC": "Symbolic Computation",
        "cs.SD": "Sound",
        "cs.SE": "Software Engineering",
        "cs.SI": "Social and Information Networks",
        "cs.SY": "Systems and Control"
    },
    "Economics": {
        "econ.EM": "Econometrics",
        "econ.GN": "General Economics",
        "econ.TH": "Theoretical Economics"
    },
    "Electrical Engineering and Systems Science": {
        "eess.AS": "Audio and Speech Processing",
        "eess.IV": "Image and Video Processing",
        "eess.SP": "Signal Processing",
        "eess.SY": "Systems and Control"
    },
    "Mathematics": {
        "math.AC": "Commutative Algebra",
        "math.AG": "Algebraic Geometry",
        "math.AP": "Analysis of PDEs",
        "math.AT": "Algebraic Topology",
        "math.CA": "Classical Analysis and ODEs",
        "math.CO": "Combinatorics",
        "math.CT": "Category Theory",
        "math.CV": "Complex Variables",
        "math.DG": "Differential Geometry",
        "math.DS": "Dynamical Systems",
        "math.FA": "Functional Analysis",
        "math.GM": "General Mathematics",
        "math.GN": "General Topology",
        "math.GR": "Group Theory",
        "math.GT": "Geometric Topology",
        "math.HO": "History and Overview",
        "math.IT": "Information Theory",
        "math.KT": "K-Theory and Homology",
        "math.LO": "Logic",
        "math.MG": "Metric Geometry",
        "math.MP": "Mathematical Physics",
        "math.NA": "Numerical Analysis",
        "math.NT": "Number Theory",
        "math.OA": "Operator Algebras",
        "math.OC": "Optimization and Control",
        "math.PR": "Probability",
        "math.QA": "Quantum Algebra",
        "math.RA": "Rings and Algebras",
        "math.RT": "Representation Theory",
        "math.SG": "Symplectic Geometry",
        "math.SP": "Spectral Theory",
        "math.ST": "Statistics Theory"
    },
    "Physics - Astrophysics": {
        "astro-ph.CO": "Cosmology and Nongalactic Astrophysics",
        "astro-ph.EP": "Earth and Planetary Astrophysics",
        "astro-ph.GA": "Astrophysics of Galaxies",
        "astro-ph.HE": "High Energy Astrophysical Phenomena",
        "astro-ph.IM": "Instrumentation and Methods for Astrophysics",
        "astro-ph.SR": "Solar and Stellar Astrophysics"
    },
    "Physics - Condensed Matter": {
        "cond-mat.dis-nn": "Disordered Systems and Neural Networks",
        "cond-mat.mes-hall": "Mesoscale and Nanoscale Physics",
        "cond-mat.mtrl-sci": "Materials Science",
        "cond-mat.other": "Other Condensed Matter",
        "cond-mat.quant-gas": "Quantum Gases",
        "cond-mat.soft": "Soft Condensed Matter",
        "cond-mat.stat-mech": "Statistical Mechanics",
        "cond-mat.str-el": "Strongly Correlated Electrons",
        "cond-mat.supr-con": "Superconductivity"
    },
    "Physics - Other": {
        "gr-qc": "General Relativity and Quantum Cosmology",
        "hep-ex": "High Energy Physics - Experiment",
        "hep-lat": "High Energy Physics - Lattice",
        "hep-ph": "High Energy Physics - Phenomenology",
        "hep-th": "High Energy Physics - Theory",
        "math-ph": "Mathematical Physics",
        "nlin.AO": "Adaptation and Self-Organizing Systems",
        "nlin.CD": "Chaotic Dynamics",
        "nlin.CG": "Cellular Automata and Lattice Gases",
        "nlin.PS": "Pattern Formation and Solitons",
        "nlin.SI": "Exactly Solvable and Integrable Systems",
        "nucl-ex": "Nuclear Experiment",
        "nucl-th": "Nuclear Theory",
        "physics.acc-ph": "Accelerator Physics",
        "physics.ao-ph": "Atmospheric and Oceanic Physics",
        "physics.app-ph": "Applied Physics",
        "physics.atm-clus": "Atomic and Molecular Clusters",
        "physics.atom-ph": "Atomic Physics",
        "physics.bio-ph": "Biological Physics",
        "physics.chem-ph": "Chemical Physics",
        "physics.class-ph": "Classical Physics",
        "physics.comp-ph": "Computational Physics",
        "physics.data-an": "Data Analysis, Statistics and Probability",
        "physics.ed-ph": "Physics Education",
        "physics.flu-dyn": "Fluid Dynamics",
        "physics.gen-ph": "General Physics",
        "physics.geo-ph": "Geophysics",
        "physics.hist-ph": "History and Philosophy of Physics",
        "physics.ins-det": "Instrumentation and Detectors",
        "physics.med-ph": "Medical Physics",
        "physics.optics": "Optics",
        "physics.plasm-ph": "Plasma Physics",
        "physics.pop-ph": "Popular Physics",
        "physics.soc-ph": "Physics and Society",
        "physics.space-ph": "Space Physics",
        "quant-ph": "Quantum Physics"
    },
    "Quantitative Biology": {
        "q-bio.BM": "Biomolecules",
        "q-bio.CB": "Cell Behavior",
        "q-bio.GN": "Genomics",
        "q-bio.MN": "Molecular Networks",
        "q-bio.NC": "Neurons and Cognition",
        "q-bio.OT": "Other Quantitative Biology",
        "q-bio.PE": "Populations and Evolution",
        "q-bio.QM": "Quantitative Methods",
        "q-bio.SC": "Subcellular Processes",
        "q-bio.TO": "Tissues and Organs"
    },
    "Quantitative Finance": {
        "q-fin.CP": "Computational Finance",
        "q-fin.EC": "Economics",
        "q-fin.GN": "General Finance",
        "q-fin.MF": "Mathematical Finance",
        "q-fin.PM": "Portfolio Management",
        "q-fin.PR": "Pricing of Securities",
        "q-fin.RM": "Risk Management",
        "q-fin.ST": "Statistical Finance",
        "q-fin.TR": "Trading and Market Microstructure"
    },
    "Statistics": {
        "stat.AP": "Applications",
        "stat.CO": "Computation",
        "stat.ME": "Methodology",
        "stat.ML": "Machine Learning",
        "stat.OT": "Other Statistics",
        "stat.TH": "Statistics Theory"
    }
}
"""

def _normalize_tool_categories(
    categories: Optional[list[str]] = None,
) -> Optional[list[str]]:
    normalized = [
        category
        for category in assert_categories(categories)
    ]
    return normalized or None


async def query_arxiv_tool(
    topic: list[str],
    max_results: int,
    categories: list[str] | None = None,
    organizations: list[str] | None = None,
    date_range_start: int | None = None,
    date_range_end: int | None = None,
):
    config_kwargs = {
        'refine_query': False,
        'rerank': True,
        'categories': _normalize_tool_categories(categories),
        'organizations': organizations,
    }
    if date_range_start is not None:
        config_kwargs['date_range_start'] = normalize_tool_start_date(
            date_range_start
        )
    if date_range_end is not None:
        config_kwargs['date_range_end'] = normalize_tool_end_date(
            date_range_end
        )
    config = QueryConfigurationArxiv(**config_kwargs)
    try:
        return await query_arxiv(
            topic,
            max_results=max_results,
            config=config,
            agent_request=True,
        )
    except Exception as exc:
        import traceback
        print(f'⚠️  Error querying arXiv: {exc}')
        print(f'Error type: {type(exc).__name__}')
        print(f'Traceback: {traceback.format_exc()}')
        return []


query_arxiv_tool.__doc__ = (
    'Search arXiv papers using query topics prepared by the agent.\n'
    'The optional `categories`, `organizations`, and date range fields are '
    'hard filters that narrow the search scope; use them only when the user '
    'asks for the constraint or the value is unambiguous.\n'
    f'{_ARXIV_CATEGORY_GUIDE.lstrip().replace(":\n\n{", ":\n{", 1)}\n'
    'Args:\n'
    '    topic: One or more concise search descriptions, phrases, or '
    'keywords.\n'
    '    max_results: Maximum number of documents to return.\n'
    '    categories: Optional hard arXiv category filters such as `cs.AI`. '
    'Use carefully. Use category IDs, not names.\n'
    '    organizations: Optional hard organization filters such as `NVIDIA`. '
    'Use carefully because missing organization metadata can narrow recall.\n'
    '    date_range_start: Optional hard start date filter as an integer in '
    'YYYYMMDD form, such as 20260428.\n'
    '    date_range_end: Optional hard end date filter as an integer in '
    'YYYYMMDD form, such as 20260428.\n'
)


async def query_pubmed_tool(
    topic: list[str],
    max_results: int,
    categories: list[str] | None = None,
    journal: list[str] | None = None,
    date_range_start: int | None = None,
    date_range_end: int | None = None,
):
    """
Search PubMed articles using query topics prepared by the agent.

Args:
    topic: One or more concise search descriptions, phrases, or keywords.
    max_results: Maximum number of documents to return.
    categories: Optional hard PubMed article category filters using fuzzy
        matching, such as `Review`, `Research Article`, `Case Report`,
        `Clinical Trial`, `Editorial`, or `Meta-Analysis`. Do not pass corpus
        names like `PubMed`, `PMC`, or `PubMed Central` here. Use carefully
        because this narrows the search scope.
    journal: Optional hard journal-title filters using fuzzy matching.
    date_range_start: Optional hard start date filter as an integer in
        YYYYMMDD form, such as 20260428.
    date_range_end: Optional hard end date filter as an integer in YYYYMMDD
        form, such as 20260428.
    """
    config_kwargs = {
        'refine_query': False,
        'rerank': True,
        'categories': normalize_pubmed_categories(categories),
        'journal': journal,
    }
    if date_range_start is not None:
        config_kwargs['date_range_start'] = normalize_tool_start_date(
            date_range_start
        )
    if date_range_end is not None:
        config_kwargs['date_range_end'] = normalize_tool_end_date(
            date_range_end
        )
    config = QueryConfigurationPubMed(**config_kwargs)
    try:
        return await query_pubmed(
            topic,
            max_results=max_results,
            config=config,
            agent_request=True,
        )
    except Exception as exc:
        import traceback
        print(f'⚠️  Error querying PubMed: {exc}')
        print(f'Error type: {type(exc).__name__}')
        print(f'Traceback: {traceback.format_exc()}')
        return []


async def query_policy_tool(
    topic: list[str],
    max_results: int,
    jurisdictions: Optional[list[PolicyJurisdiction]] = None,
):
    """
Search US state policy documents using query topics prepared by the agent.

Args:
    topic: One or more concise search descriptions, phrases, or keywords.
    max_results: Maximum number of documents to return.
    jurisdictions: Optional jurisdiction filters. Use only when the user
        explicitly asks for a state. Supported values are `US-CA`, `US-TX`,
        and `US-WA`.

Returns:
    List of unified policy document metadata.
    """
    config = QueryConfigurationPolicy(
        refine_query=False,
        rerank=True,
        jurisdictions=jurisdictions,
    )

    try:
        return await query_policy(
            topic,
            max_results=max_results,
            config=config,
            agent_request=True,
        )
    except Exception as exc:
        import traceback
        print(f'⚠️  Error querying policy: {exc}')
        print(f'Error type: {type(exc).__name__}')
        print(f'Traceback: {traceback.format_exc()}')
        return []


async def query_github_tool(
    topic: list[str],
    max_results: int,
    repos: list[str] | None = None,
    branch: str | None = None,
):
    """
Search synced GitHub repository markdown documents using query topics prepared
by the agent.

GitHub search is chunk-first: it searches prepared document chunks, aggregates
matching chunks back to file-level results, and returns unified GitHub document
metadata with matching chunk snippets.

Args:
    topic: One or more concise search descriptions, phrases, or keywords.
    max_results: Maximum number of documents to return.
    repos: Optional hard repo filters in `owner/repo` form. Use only when the
        user explicitly names a repo or the repo scope is unambiguous.
    branch: Optional hard branch filter, such as `main`.

Returns:
    List of unified GitHub document metadata.
    """
    config = QueryConfigurationGitHub(
        refine_query=False,
        rerank=True,
        repos=repos or [],
        branch=branch,
    )
    try:
        result = await query_github_documents(
            topic_query_text(normalize_topic_items(topic)),
            max_results=max_results,
            config=config,
        )
        if result:
            return result
        pending = 0
        try:
            pending = await asyncio.wait_for(
                count_github_documents_needing_chunks(
                    repos=repos or [],
                    branch=branch,
                ),
                timeout=1.0,
            )
        except Exception as exc:
            logger.debug('GitHub chunk readiness warning skipped: %s', exc)
        if pending:
            return [{
                'source': 'github',
                'error': GITHUB_CHUNKS_NOT_READY_MESSAGE,
                'pending_documents': pending,
            }]
        return result
    except Exception as exc:
        import traceback
        print(f'⚠️  Error querying GitHub: {exc}')
        print(f'Error type: {type(exc).__name__}')
        print(f'Traceback: {traceback.format_exc()}')
        return []


async def fetch_markdown_by_id_for_analysis(identifier: str):
    """Fetch markdown for a supported document source.

    Note:
        When users only need to view Markdown without analysis, DO NOT use
        this tool. Use `fetch_markdown_by_id_for_view` to obtain a
        placeholder and let subsequent post-processing expand the
        placeholder into the original Markdown text. Simply return the
        placeholder in these cases.
        ONLY use this tool when you need to analyze the Markdown content.

    Args:
        identifier: The unified document identifier.

    Example:
        - Source-agnostic DOI: `DOI:10.xxxx/yyyy`
        - arXiv paper: `arXiv:2501.01234`
        - PubMed PMCID: `PMCID:PMCxxxxxxxxxx`
        - PubMed PMID: `PMID:xxxxxxxx`
        - Policy document:
          `Policy:US-CA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
          `Policy:US-TX:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
          `Policy:US-WA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - GitHub document:
          `GitHub:<owner>/<repo>@<branch>:<path>`

    Returns:
        The markdown content for the target document.
    """
    _, markdown = await get_markdown_by_id(identifier, return_content=True)
    if markdown:
        return markdown
    _, fallback_markdown = await get_markdown_by_id(
        identifier,
        return_content=False,
        fast=True,
    )
    return fallback_markdown


async def fetch_markdown_by_id_for_view(identifier: str):
    """Fetch markdown placeholder for a supported document source.

    Note:
        When users only need to view Markdown without analysis, using this
        tool to obtain a placeholder is appropriate. Subsequent
        post-processing will then expand the placeholder into the original
        Markdown text. Simply return the placeholder in these cases. Notify
        the user that document content cannot be retrieved when this
        function returns None.

    Args:
        identifier: The unified document identifier.

    Example:
        - Source-agnostic DOI: `DOI:10.xxxx/yyyy`
        - arXiv paper: `arXiv:2501.01234`
        - PubMed PMCID: `PMCID:PMCxxxxxxxxxx`
        - PubMed PMID: `PMID:xxxxxxxx`
        - Policy document:
          `Policy:US-CA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
          `Policy:US-TX:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
          `Policy:US-WA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - GitHub document:
          `GitHub:<owner>/<repo>@<branch>:<path>`

    Returns:
        The markdown content placeholder for the target document.
    """
    record = await get_meta_by_id(identifier)
    return f'MARKDOWN: {record["id"]}' if record else None


async def expand_markdown_placeholders(text: str) -> str:
    if 'MARKDOWN:' not in text:
        return text
    matches = list(MARKDOWN_PATTERN.finditer(text))
    if not matches:
        return text

    placeholder_ids: list[str] = []
    for match in matches:
        placeholder_id = match.group(1).strip()
        if placeholder_id and placeholder_id not in placeholder_ids:
            placeholder_ids.append(placeholder_id)

    expanded_markdown: dict[str, str] = {}
    for placeholder_id in placeholder_ids:
        try:
            content = await fetch_markdown_by_id_for_analysis(placeholder_id)
        except Exception as exc:
            logger.exception(
                'Failed to expand markdown placeholder %s: %s',
                placeholder_id,
                exc,
            )
            return MARKDOWN_EXPAND_ERROR

        logger.info(
            'Expanded markdown for %s: %s',
            placeholder_id,
            'Success' if content else 'Failed',
        )
        if not content:
            return MARKDOWN_EXPAND_ERROR
        expanded_markdown[placeholder_id] = content

    def replace(match: re.Match) -> str:
        placeholder_id = match.group(1).strip()
        return expanded_markdown.get(placeholder_id, MARKDOWN_EXPAND_ERROR)

    expanded_text = MARKDOWN_PATTERN.sub(replace, text)
    if MARKDOWN_EXPAND_ERROR in expanded_text:
        return MARKDOWN_EXPAND_ERROR
    return expanded_text


async def get_meta_by_id(identifier: str) -> dict:
    """Fetch document meta for a given supported source document.

    Args:
        identifier: The unified document identifier.

    Example:
        - Source-agnostic DOI: `DOI:10.xxxx/yyyy`
        - arXiv paper: `arXiv:2501.01234`
        - PubMed PMCID: `PMCID:PMCxxxxxxxxxx`
        - PubMed PMID: `PMID:xxxxxxxx`
        - Policy document:
          `Policy:US-CA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
          `Policy:US-TX:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
          `Policy:US-WA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - GitHub document:
          `GitHub:<owner>/<repo>@<branch>:<path>`

    Returns:
        The structured metadata for the target document.
    """
    source, _, id_value = parse_identifier(identifier)
    if source == 'doi':
        record = await _get_meta_by_doi(id_value)
        if record is None:
            raise LookupError('Record not found')
        return record
    if source == 'arxiv':
        record = await get_arxiv_paper_info_by_id(identifier)
    elif source == 'pubmed':
        record = await get_pubmed_article_info_by_id(identifier)
    elif source == 'policy':
        record = await get_policy_meta_by_id(identifier)
    elif source == 'github':
        record = await get_github_document_meta_by_id(identifier)
    else:
        raise ValueError(f'Unsupported identifier source: {source}')
    if record is None:
        raise LookupError('Record not found')
    _request_meta_markdown_priority(record)
    return record


async def get_current_time() -> dict[str, str]:
    """Return the current time and date from the server clock.

    Use this tool when the user asks about the current time, today's date,
    relative dates, or whether a date is in the past or future.

    Returns:
        Current local and UTC timestamps, dates, and timezone information.
    """
    local_now = datetime.now().astimezone()
    utc_now = datetime.now(timezone.utc)
    return {
        'current_datetime': local_now.isoformat(),
        'current_date': local_now.date().isoformat(),
        'timezone': str(local_now.tzinfo),
        'utc_datetime': utc_now.isoformat(),
        'utc_date': utc_now.date().isoformat(),
    }


async def get_knowledge_cutoff_date() -> dict[str, str | None]:
    """Return the latest knowledge cutoff dates for local corpora.

    Use this tool when the user asks about data freshness, corpus coverage,
    whether the local arXiv/PubMed/policy indexes include recent documents, or
    what the local knowledge cutoff is.

    Returns:
        Cutoff dates for the arXiv, PubMed, and policy corpora.
    """
    arxiv_cutoff, pubmed_cutoff, policy_cutoffs = await asyncio.gather(
        get_arxiv_knowledge_cutoff_date(),
        get_pubmed_knowledge_cutoff_date(),
        get_policy_knowledge_cutoff_dates(),
    )
    result = {
        'arxiv_cutoff_date': arxiv_cutoff,
        'pubmed_cutoff_date': pubmed_cutoff,
    }
    result.update(policy_cutoffs)
    return normalize_knowledge_cutoffs(result)


async def get_markdown_by_id(
    identifier: str,
    return_content: bool = False,
    fast: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    """Return a Markdown URL or Markdown content for a supported document.

    return_content controls response shape only. It does not bypass the
    document cache or force an upstream fetch.
    """
    source, _, id_value = parse_identifier(identifier)
    if source == 'doi':
        return await _get_markdown_by_doi(
            id_value,
            return_content=return_content,
            fast=fast,
        )
    if source == 'arxiv':
        return await get_arxiv_markdown_content(
            identifier,
            return_content=return_content,
            fast=fast,
        )
    if source == 'pubmed':
        return await get_pubmed_markdown_content(
            identifier,
            return_content=return_content,
            fast=fast,
        )
    if source == 'policy':
        return await get_policy_markdown_content(
            identifier,
            return_content=return_content,
            fast=fast,
        )
    if source == 'github':
        return await get_github_markdown_content(
            identifier,
            return_content=return_content,
            fast=fast,
        )
    return None, None


async def get_preview_by_id(
    identifier: str,
    refresh: bool = False,
) -> Optional[str]:
    try:
        record = await get_meta_by_id(identifier)
        standard_id = _standard_document_id_from_meta(record)
        if not refresh:
            cached_url = await cached_public_markdown_preview_url(standard_id)
            if cached_url:
                return cached_url
        _, markdown = await get_markdown_by_id(identifier, fast=True)
        if not markdown:
            raise ValueError(f'Markdown not found for {identifier}')
        return await generate_markdown_preview(
            standard_id,
            markdown,
            refresh=refresh,
        )
    except Exception as exc:
        logger.exception(
            'Error generating preview for %s: %s',
            identifier,
            exc,
        )
        return 'https://webstatics.ii.inc/OGImages/OGImage-Commons.png'


async def _get_document_prepare_lock(document_id: str) -> asyncio.Lock:
    return await _chunk_ready_locks.get(document_id)


def _standard_document_id_from_meta(record: dict) -> str:
    identifier = str(record.get('id') or '').strip()
    source, id_type, id_value = parse_identifier(identifier)

    if source == 'arxiv':
        paper_id = str(id_value).strip()
        if not paper_id:
            raise ValueError(f'Unable to resolve arXiv paper id: {identifier}')
        return normalize_standard_document_id('arxiv', paper_id)

    if source == 'pubmed':
        prefix = 'PMC' if id_type == 'pmcid' else 'PM'
        return normalize_standard_document_id('pubmed', f'{prefix}{id_value}')

    if source == 'policy':
        return identifier

    if source == 'github':
        return normalize_standard_document_id('github', identifier)

    raise ValueError(f'Unsupported preview source: {source}')


async def ensure_document_chunk_storage() -> None:
    global _chunk_storage_ready
    if _chunk_storage_ready:
        return

    async with _chunk_storage_lock:
        if _chunk_storage_ready:
            return

        sql_statements = build_sys_chunks_storage_statements(
            table_name=DOCUMENT_CHUNKS_TABLE,
        )

        for sql in sql_statements:
            await execute_query(sql, access_mode='primary')

        _chunk_storage_ready = True


async def _get_chunk_readiness_stats(
    document_id: str,
    *,
    content_hash: str | None = None,
    chunk_policy_id: str | None = None,
) -> dict:
    rows = await execute_query(
        build_get_chunk_readiness_stats_sql(
            table_name=DOCUMENT_CHUNKS_TABLE,
            include_chunk_policy_id=chunk_policy_id is not None,
        ),
        (
            content_hash,
            content_hash,
            *(
                (chunk_policy_id, chunk_policy_id)
                if chunk_policy_id is not None else ()
            ),
            document_id,
        ),
        access_mode='read',
    )
    return rows[0] if rows else {'total_count': 0, 'matching_count': 0}


async def _upsert_document_chunk(
    document_id: str,
    chunk_id: int,
    content: str,
    vector: list[float],
    *,
    content_hash: str = '',
    chunk_policy_id: str = '',
    dry_run: bool = False,
) -> None:
    sql = build_upsert_document_chunk_sql(
        table_name=DOCUMENT_CHUNKS_TABLE,
        include_chunk_policy_id=bool(chunk_policy_id),
    )
    values = (document_id, chunk_id, content_hash)
    if chunk_policy_id:
        values += (chunk_policy_id,)
    values += (content, vector)

    if dry_run:
        logger.info(
            '[DRY RUN] sys_chunks upsert document_id=%s chunk_id=%s',
            document_id,
            chunk_id,
        )
        return

    await execute_query(sql, values, access_mode='primary')


async def _embed_and_store_chunk(
    document_id: str,
    chunk_id: int,
    content: str,
    *,
    content_hash: str = '',
    chunk_policy_id: str = '',
    dry_run: bool = False,
) -> None:
    vector = await text_encode(content)
    if not vector:
        raise RuntimeError(
            f'Failed to compute embedding for {document_id} chunk {chunk_id}'
        )

    await _upsert_document_chunk(
        document_id,
        chunk_id,
        content,
        vector,
        content_hash=content_hash,
        chunk_policy_id=chunk_policy_id,
        dry_run=dry_run,
    )


async def _embed_chunk_vector(
    document_id: str,
    chunk_id: int,
    content: str,
) -> list[float]:
    vector = await text_encode(content)
    if not vector:
        raise RuntimeError(
            f'Failed to compute embedding for {document_id} chunk {chunk_id}'
        )
    return vector


async def _prepare_document_chunks(
    document_id: str,
    chunks: list[str],
    *,
    content_hash: str = '',
    chunk_policy_id: str = '',
    dry_run: bool = False,
) -> None:
    if dry_run:
        logger.info(
            '[DRY RUN] sys_chunks rebuild document_id=%s chunks=%s',
            document_id,
            len(chunks),
        )
        return

    started_at = time.perf_counter()
    logger.info(
        'sys_chunks embedding start document_id=%s chunks=%s '
        'concurrency=%s',
        document_id,
        len(chunks),
        CHUNK_EMBED_CONCURRENCY,
    )
    semaphore = asyncio.Semaphore(CHUNK_EMBED_CONCURRENCY)

    async def worker(chunk_id: int, content: str) -> None:
        async with semaphore:
            await _embed_and_store_chunk(
                document_id,
                chunk_id,
                content,
                content_hash=content_hash,
                chunk_policy_id=chunk_policy_id,
                dry_run=dry_run,
            )

    tasks = [
        asyncio.create_task(worker(chunk_id, content))
        for chunk_id, content in enumerate(chunks)
    ]

    try:
        for task in asyncio.as_completed(tasks):
            await task
    except Exception:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    await execute_query(
        build_delete_stale_document_chunks_sql(
            table_name=DOCUMENT_CHUNKS_TABLE,
        ),
        (document_id, len(chunks)),
        access_mode='primary',
    )
    elapsed = time.perf_counter() - started_at
    chunks_per_second = len(chunks) / elapsed if elapsed > 0 else 0.0
    logger.info(
        'sys_chunks embedding done document_id=%s chunks=%s '
        'elapsed=%.3fs chunks_per_second=%.2f',
        document_id,
        len(chunks),
        elapsed,
        chunks_per_second,
    )


async def _prepare_document_chunks_atomic_replace(
    document_id: str,
    chunks: list[str],
    *,
    content_hash: str = '',
    chunk_policy_id: str = '',
    dry_run: bool = False,
) -> None:
    if dry_run:
        logger.info(
            '[DRY RUN] sys_chunks atomic rebuild document_id=%s chunks=%s',
            document_id,
            len(chunks),
        )
        return

    started_at = time.perf_counter()
    logger.info(
        'sys_chunks atomic embedding start document_id=%s chunks=%s '
        'concurrency=%s',
        document_id,
        len(chunks),
        CHUNK_EMBED_CONCURRENCY,
    )
    semaphore = asyncio.Semaphore(CHUNK_EMBED_CONCURRENCY)

    async def worker(chunk_id: int, content: str):
        async with semaphore:
            vector = await _embed_chunk_vector(document_id, chunk_id, content)
            return chunk_id, content, vector

    tasks = [
        asyncio.create_task(worker(chunk_id, content))
        for chunk_id, content in enumerate(chunks)
    ]
    try:
        chunk_rows = [await task for task in asyncio.as_completed(tasks)]
    except Exception:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    chunk_rows.sort(key=lambda item: item[0])

    values = [document_id]
    for chunk_id, content, vector in chunk_rows:
        values.extend([document_id, chunk_id, content_hash])
        if chunk_policy_id:
            values.append(chunk_policy_id)
        values.extend([content, vector])
    await execute_query(
        build_replace_document_chunks_sql(
            table_name=DOCUMENT_CHUNKS_TABLE,
            chunk_count=len(chunk_rows),
            include_chunk_policy_id=bool(chunk_policy_id),
        ),
        tuple(values),
        access_mode='primary',
    )
    elapsed = time.perf_counter() - started_at
    chunks_per_second = len(chunks) / elapsed if elapsed > 0 else 0.0
    logger.info(
        'sys_chunks atomic embedding done document_id=%s chunks=%s '
        'elapsed=%.3fs chunks_per_second=%.2f',
        document_id,
        len(chunks),
        elapsed,
        chunks_per_second,
    )


async def prepare_document_chunks_for_markdown(
    document_id: str,
    markdown: str,
    *,
    content_hash: str = '',
    chunk_policy_id: str = '',
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    chunks: list[str] | None = None,
    atomic_replace: bool = False,
    dry_run: bool = False,
) -> bool:
    await ensure_document_chunk_storage()
    chunk_started_at = time.perf_counter()
    if chunks is None:
        if chunk_size is None and chunk_overlap is None:
            chunks = chunk(markdown)
        else:
            chunks = chunk(
                markdown,
                size=1024 if chunk_size is None else chunk_size,
                overlap=1 if chunk_overlap is None else chunk_overlap,
            )
    chunk_elapsed = time.perf_counter() - chunk_started_at
    if not chunks:
        raise Exception('Document chunking failed: No chunks produced')
    logger.info(
        'Preparing sys_chunks for %s: chunks=%s markdown_chars=%s '
        'content_hash=%s chunk_size=%s chunk_overlap=%s atomic_replace=%s '
        'chunk_policy_id=%s chunk_elapsed=%.3fs',
        document_id,
        len(chunks),
        len(markdown),
        content_hash,
        chunk_size,
        chunk_overlap,
        atomic_replace,
        chunk_policy_id,
        chunk_elapsed,
    )
    if atomic_replace:
        await _prepare_document_chunks_atomic_replace(
            document_id,
            chunks,
            content_hash=content_hash,
            chunk_policy_id=chunk_policy_id,
            dry_run=dry_run,
        )
        return True
    await _prepare_document_chunks(
        document_id,
        chunks,
        content_hash=content_hash,
        chunk_policy_id=chunk_policy_id,
        dry_run=dry_run,
    )
    return True


async def get_chunks_ready(
    document_id: str,
    dry_run: bool = False,
) -> bool:
    """Ensure document chunks are ready in the database.

    1. Check if chunks exist for the document_id.
    2. If not, fetch markdown, chunk it, and insert into DB.
    """
    source, _, _ = parse_identifier(document_id)
    if source not in {'arxiv', 'pubmed'}:
        raise ValueError(
            f'Chunk preparation is not supported for source: {source}'
        )
    content_hash: str | None = None
    chunk_size: int | None = None
    chunk_overlap: int | None = None

    await ensure_document_chunk_storage()

    if random.random() < 0.01 and not dry_run:
        await execute_query(
            f"DELETE FROM {DOCUMENT_CHUNKS_TABLE} "
            "WHERE updated_at < NOW() - INTERVAL '5 years'",
            access_mode='primary',
        )

    document_lock = await _get_document_prepare_lock(document_id)
    async with document_lock:
        stats = await _get_chunk_readiness_stats(
            document_id,
            content_hash=content_hash,
        )
        if (
            stats['total_count'] > 0
            and stats.get('matching_count', 0) == stats['total_count']
            and not dry_run
        ):
            return True
        if content_hash and stats['total_count'] > 0 and not dry_run:
            await execute_query(
                f'DELETE FROM {DOCUMENT_CHUNKS_TABLE} WHERE document_id = %s',
                (document_id,),
                access_mode='primary',
            )

        markdown = await fetch_markdown_by_id_for_analysis(document_id)
        if not markdown:
            raise Exception('Document analysis failed')

        await prepare_document_chunks_for_markdown(
            document_id,
            markdown,
            content_hash=content_hash or '',
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            dry_run=dry_run,
        )

    return True


async def query_chunks_in_document(
    document_id: str,
    topic: list[str],
    limit: int,
) -> List[str]:
    """Query document chunks using topics prepared by the agent.

    Note:
        Use this tool to search within a specific document. It takes a
        document ID and topic phrases, then returns the most relevant chunks
        from that document using hybrid semantic and keyword matching.

    Args:
        document_id: The unified document identifier.
        topic: One or more concise search descriptions, phrases, or keywords.
        limit: Max number of chunks to return.

    Example:
        - arXiv paper: `arXiv:2501.01234`
        - PubMed PMCID: `PMCID:PMCxxxxxxxxxx`
        - PubMed PMID: `PMID:xxxxxxxx`
        - Policy document:
          `Policy:US-CA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
          `Policy:US-TX:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
          `Policy:US-WA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - GitHub document:
          `GitHub:<owner>/<repo>@<branch>:<path>`

    Returns:
        List of chunk contents.
    """
    topic_items = normalize_topic_items(topic)
    query_text = topic_query_text(topic_items)
    source, _, _ = parse_identifier(document_id)
    if source == 'policy':
        return await query_policy_chunks_in_document(
            document_id,
            topic_items,
            limit=limit,
        )

    document_filter_sql = '{alias}.document_id = %s'
    document_filter_values = None
    if source == 'github':
        readiness = await get_github_document_chunk_readiness(document_id)
        if not readiness.get('exists'):
            raise Exception(f'GitHub document not found: {document_id}')
        if not readiness.get('ready'):
            logger.warning(
                'GitHub chunks requested before ready: %s total=%s matching=%s',
                document_id,
                readiness.get('total_count', 0),
                readiness.get('matching_count', 0),
            )
            raise Exception(GITHUB_CHUNKS_NOT_READY_MESSAGE)
        document_filter_sql = (
            '{alias}.document_id = %s AND {alias}.content_hash = %s'
        )
        document_filter_values = (
            document_id,
            str(readiness.get('content_hash') or ''),
        )
    else:
        ready = await get_chunks_ready(document_id)
        if not ready:
            raise Exception('Error analyzing document.')

    query_vectors = await text_encode([query_text], query=True)
    if not query_vectors:
        raise Exception('Error querying document.')
    query_vector = query_vectors[0]
    rerank_input_limit = get_rerank_input_limit(limit)
    candidates = await query_hybrid_chunks_in_document(
        table_name=DOCUMENT_CHUNKS_TABLE,
        bm25_index_name=DOCUMENT_CHUNK_BM25_INDEX,
        document_filter_sql=document_filter_sql,
        candidate_id_column='id',
        order_column='chunk_id',
        query_vector=query_vector,
        topic_or_keyword=query_text,
        document_id_value=document_id,
        document_filter_values=document_filter_values,
        limit=rerank_input_limit,
        vector_candidate_k=rerank_input_limit,
        bm25_candidate_k=rerank_input_limit,
        vector_conf_full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
        vector_conf_zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
        bm25_weight=HYBRID_BM25_WEIGHT,
    )
    if len(candidates) <= 1:
        return candidates[:limit]
    try:
        scores = await rerank(
            query_text,
            [candidate[:1536] for candidate in candidates],
        )
        ranked = sorted(
            zip(candidates, scores),
            key=lambda item: item[1],
            reverse=True,
        )
        return [candidate for candidate, _ in ranked[:limit]]
    except Exception as exc:
        logger.warning(
            'chunk rerank failed for %s: %s',
            document_id,
            exc,
        )
        return candidates[:limit]


__all__ = [
    'expand_markdown_placeholders',
    'fetch_markdown_by_id_for_analysis',
    'fetch_markdown_by_id_for_view',
    'get_chunks_ready',
    'get_current_time',
    'get_knowledge_cutoff_date',
    'get_markdown_by_id',
    'get_meta_by_id',
    'get_preview_by_id',
    'MARKDOWN_EXPAND_ERROR',
    'MARKDOWN_PATTERN',
    'prepare_document_chunks_for_markdown',
    'query_arxiv_tool',
    'query_chunks_in_document',
    'query_github_tool',
    'query_policy_tool',
    'query_pubmed_tool',
]
