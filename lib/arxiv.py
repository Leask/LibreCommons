from __future__ import annotations

import base64
import hashlib
import calendar
import json
import logging
import mimetypes
import asyncio
import os
import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote, unquote_to_bytes, urlsplit
from uuid import uuid4
from xml.etree import ElementTree as ET

from pydantic import BaseModel, ConfigDict
from pydantic.json_schema import SkipJsonSchema

from lib.db import (
    SUB_QUERY_COUNT,
    execute_query,
    query,
)
from lib.env import GlobalConfig
from lib.embedding import text_encode
from lib.ocr import ocr
from lib.llm import refine_query
from lib.reranker import (
    MAX_RERANK_INPUT_LEN,
    get_rerank_input_limit,
    rerank,
)
from lib.gcs import build_arxiv_pdf_url as build_gcs_url
from lib.arxiv_html2md import (
    ARXIV_HTML_TIMEOUT,
    _split_arxiv_version_suffix,
    download_arxiv_html,
    is_arxiv_latexml_error_markdown,
    parse_arxiv_html_to_markdown,
)
from lib.document import (
    cached_markdown,
    download_cached_markdown,
    normalize_standard_document_id,
    pack_ocr_markdown,
    upload_asset,
    upload_markdown,
)
from lib.oai import BaseOAIHarvester, get_request_rate_limiter
from lib.retrieval import (
    DEFAULT_RESULTS,
    HYBRID_BM25_WEIGHT,
    HYBRID_SEMANTIC_SCORE_MAX,
    HYBRID_VECTOR_CONF_FULL_DISTANCE,
    HYBRID_VECTOR_CONF_ZERO_DISTANCE,
    MAX_RESULTS,
    MAX_SUBQUERY_COUNT,
    SCORING_YEAR_RANGE,
    download_resource,
    get_public_base_url,
    normalize_doi,
    normalize_topic_items,
    pack_document_meta,
    pack_resp_for_agent,
    pack_max_score,
    parse_identifier,
    query_cache_async,
    topic_query_text,
    unaccent,
    upsert_cache_async,
)
from lib.markdown_queue import request_markdown_priority_for_documents_soon
from lib.upstream import UpstreamBusyError, delay_upstream_start_slot
from lib.worker_claims import (
    release_worker_claim_safely,
    try_claim_worker_task,
)
from lib.db import SCHEMA, index_name, table_name
from lib.sql import (
    build_arxiv_filter_sql,
    build_enriched_arxiv_search_sql,
    build_fetch_arxiv_paper_info_sql,
    build_hybrid_search_arxiv_sql,
    build_insert_arxiv_metadata_sql,
    build_upsert_arxiv_metadata_sql,
    hybrid_bm25_component_sql,
    hybrid_vector_component_sql,
)
from lib.utilitas import (
    HEADERS,
    fetch_async,
)


logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)

ARXIV_TABLE_NAME = table_name('data_arxiv')
ARXIV_ORGANIZATION_TABLE_NAME = table_name('data_arxiv_organizations')
ARXIV_HYBRID_VECTOR_COMPONENT_SQL = hybrid_vector_component_sql(
    'scored.vector_distance',
    'scored.vector_sim',
    full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
    zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
)
ARXIV_HYBRID_BM25_COMPONENT_SQL = hybrid_bm25_component_sql(
    'scored.bm25_norm',
    weight=HYBRID_BM25_WEIGHT,
)
ARXIV_VECTOR_ONLY_SIM_SQL = (
    'GREATEST(\n'
    '                0.0::double precision,\n'
    '                1.0::double precision\n'
    '                    - (\n'
    '                        (\n'
    '                            docs.vector_distance::double precision\n'
    '                            * docs.vector_distance::double precision\n'
    '                        ) / 2.0::double precision\n'
    '                    )\n'
    '            )'
)
ARXIV_VECTOR_ONLY_COMPONENT_SQL = hybrid_vector_component_sql(
    'docs.vector_distance',
    ARXIV_VECTOR_ONLY_SIM_SQL,
    full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
    zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
)


def normalize_arxiv_paper_id(paper_id: str) -> str:
    _, _, normalized = parse_identifier(f'arxiv:{paper_id}')
    return str(normalized)


def build_arxiv_pdf_url(paper_id: str, *, with_suffix: bool = False) -> str:
    paper_id = str(paper_id or '').strip()
    if not paper_id:
        return ''
    suffix = '.pdf' if with_suffix else ''
    return f'https://arxiv.org/pdf/{paper_id}{suffix}'


def _looks_like_legacy_arxiv_id(paper_id: str) -> bool:
    return bool(re.fullmatch(r'\d{7}', str(paper_id or '').strip()))


def _arxiv_archive_from_category(category: str) -> str:
    category = str(category or '').strip()
    if not category:
        return ''
    if '.' in category:
        return category.split('.', 1)[0]
    return category


def _legacy_arxiv_archive_candidates(
    categories: Optional[Sequence[str]],
) -> list[str]:
    archives: list[str] = []
    seen: set[str] = set()
    for category in categories or []:
        archive = _arxiv_archive_from_category(category)
        if not archive:
            continue
        key = archive.casefold()
        if key in seen:
            continue
        seen.add(key)
        archives.append(archive)
    return archives


def arxiv_pdf_id_candidates(
    paper_id: str,
    categories: Optional[Sequence[str]] = None,
) -> list[str]:
    base_id, _ = _split_arxiv_version_suffix(str(paper_id or '').strip())
    base_id = normalize_arxiv_paper_id(base_id)
    candidates = [base_id]
    if '/' not in base_id and _looks_like_legacy_arxiv_id(base_id):
        for archive in _legacy_arxiv_archive_candidates(categories):
            candidates.append(f'{archive}/{base_id}')

    normalized: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = candidate.casefold()
        if key not in seen:
            seen.add(key)
            normalized.append(candidate)
    return normalized
# ---------------------------------------------------------------------------
# ArXiv OAI harvesting


ARXIV_DATASET = 'arxiv'
OAI_ENDPOINT = 'https://oaipmh.arxiv.org/oai'
HARVEST_START_DATE = date(2025, 1, 1)
REQUEST_TIMEOUT = (10, 60)
SLEEP_SECONDS = 10
ARXIV_OAI_RATE_LIMIT_KEY = 'arxiv_oai'
ARXIV_OAI_MIN_INTERVAL_SECONDS = 3.1
ARXIV_API_RATE_LIMIT_KEY = 'arxiv_api'
ARXIV_FETCH_MIN_INTERVAL_SECONDS = 0.5
ARXIV_PDF_RATE_LIMIT_KEY = 'arxiv_pdf'
ARXIV_HTML_MIN_MARKDOWN_LINES = 3
ARXIV_RSS_ENDPOINT = 'https://rss.arxiv.org/rss'
ARXIV_CATEGORY_TAXONOMY_URL = 'https://arxiv.org/category_taxonomy'
ARXIV_RSS_INTERVAL_SECONDS = 60 * 60
ARXIV_RSS_TOO_MANY_REQUESTS_BACKOFF_SECONDS = 60.0
ARXIV_RSS_REQUEST_TIMEOUT = REQUEST_TIMEOUT
ARXIV_RSS_HEADERS = {
    **HEADERS,
    'Cache-Control': 'no-cache',
    'Pragma': 'no-cache',
}
FALLBACK_ARXIV_ARCHIVES = [
    'astro-ph',
    'cond-mat',
    'cs',
    'econ',
    'eess',
    'gr-qc',
    'hep-ex',
    'hep-lat',
    'hep-ph',
    'hep-th',
    'math',
    'math-ph',
    'nlin',
    'nucl-ex',
    'nucl-th',
    'physics',
    'q-bio',
    'q-fin',
    'quant-ph',
    'stat',
]

OAI_NS = {'oai': 'http://www.openarchives.org/OAI/2.0/'}
ARXIV_NS = {'arxiv': 'http://arxiv.org/OAI/arXiv/'}
ARXIV_RAW_NS = {'raw': 'http://arxiv.org/OAI/arXivRaw/'}
RSS_NS = {
    'arxiv': 'http://arxiv.org/schemas/atom',
    'dc': 'http://purl.org/dc/elements/1.1/',
}


def _count_nonempty_markdown_lines(markdown: Optional[str]) -> int:
    if not markdown:
        return 0
    return sum(1 for line in markdown.splitlines() if line.strip())


def _is_arxiv_markdown_too_short(markdown: Optional[str]) -> bool:
    return _count_nonempty_markdown_lines(markdown) < (
        ARXIV_HTML_MIN_MARKDOWN_LINES
    )


@dataclass
class ArxivRecord:
    paper_id: str
    submitter: str
    title: str
    abstract: str
    authors: List[str]
    comments: str
    journal_ref: str
    doi: str
    report_no: str
    categories: List[str]
    license: str
    created: Optional[datetime]
    updated: Optional[datetime]
    version: int


@dataclass
class ArxivRawSupplement:
    submitter: str
    version: int


def parse_arxiv_datetime(value: str) -> Optional[datetime]:
    if not value:
        return None
    value = value.strip()
    if not value:
        return None
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        try:
            return datetime.fromisoformat(value + 'T00:00:00')
        except Exception:  # pragma: no cover - defensive
            return None


def _iso_or_none(value: Optional[datetime]) -> Optional[str]:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time()).isoformat()
    return None


def extract_version(arxiv_node: ET.Element) -> int:
    versions: List[str] = []
    for version_node in arxiv_node.findall('arxiv:version', ARXIV_NS):
        name = version_node.get('version') or version_node.get('name')
        if name:
            versions.append(name.strip())
    return normalize_version(versions)


def extract_raw_version(raw_node: ET.Element) -> int:
    versions: List[str] = []
    for version_node in raw_node.findall('raw:version', ARXIV_RAW_NS):
        name = version_node.get('version') or version_node.get('name')
        if name:
            versions.append(name.strip())
    return normalize_version(versions)


def encode_publish_date(value: Optional[date | datetime]) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, datetime):
        current = value.date()
    elif isinstance(value, date):
        current = value
    else:  # pragma: no cover - defensive
        return None
    return current.year * 10000 + current.month * 100 + current.day


def record_to_dict(record: ArxivRecord) -> dict:
    return {
        'paper_id': record.paper_id,
        'submitter': record.submitter,
        'title': record.title,
        'abstract': record.abstract,
        'authors': record.authors,
        'comments': record.comments,
        'journal_ref': record.journal_ref,
        'doi': record.doi,
        'report_no': record.report_no,
        'categories': record.categories,
        'license': record.license,
        'version': normalize_version(record.version),
        'created': _iso_or_none(record.created),
        'updated': _iso_or_none(record.updated),
    }


def _clean_text(node: Optional[ET.Element]) -> str:
    if node is None or node.text is None:
        return ''
    return node.text.strip()


def _parse_author(author_node: ET.Element) -> str:
    forenames = _clean_text(author_node.find('arxiv:forenames', ARXIV_NS))
    keyname = _clean_text(author_node.find('arxiv:keyname', ARXIV_NS))
    suffix = _clean_text(author_node.find('arxiv:suffix', ARXIV_NS))
    name_parts = [part for part in [forenames, keyname] if part]
    name = ' '.join(name_parts).strip()
    if suffix:
        name = f"{name}, {suffix}"
    return name or keyname or forenames


def normalize_authors(authors: List[str]) -> List[str]:
    normalized: List[str] = []
    for author in authors:
        if not author:
            continue
        author = author.strip()
        if not author:
            continue
        if ':' in author:
            _, suffix = author.split(':', 1)
            suffix = suffix.strip()
            if suffix:
                parts = [part.strip()
                         for part in suffix.split(',') if part.strip()]
                normalized.extend(parts)
                continue
            author = author.replace(':', ' ').strip()
        if author:
            normalized.append(author)
    return [name for name in normalized if name]


def normalize_submitter(submitter: Optional[Union[Sequence[str], str]]) -> str:
    if submitter is None:
        return ''
    if isinstance(submitter, str):
        return submitter.strip()
    normalized: List[str] = []
    for value in submitter or []:
        value = str(value or '').strip()
        if value and value not in normalized:
            normalized.append(value)
    return ', '.join(normalized)


def normalize_categories(categories: Union[Sequence[str], str]) -> List[str]:
    normalized_categories: Dict[str, str] = {}
    if isinstance(categories, str):
        categories = [categories]
    for raw_category in categories or []:
        if not raw_category:
            continue
        for category in str(raw_category).split():
            normalized = category.strip()
            if normalized:
                key = normalized.casefold()
                if key not in normalized_categories:
                    normalized_categories[key] = normalized
    return [
        normalized_categories[key]
        for key in sorted(normalized_categories)
    ]


async def fetch_existing_ids(paper_ids: Sequence[str]) -> set:
    if not paper_ids:
        return set()
    normalized_ids = [normalize_arxiv_paper_id(paper_id)
                      for paper_id in paper_ids]
    rows = await query(
        f'SELECT id FROM {ARXIV_TABLE_NAME} WHERE id = ANY(%s::citext[])',
        (normalized_ids,),
    )
    return {str(row['id']).lower() for row in rows}


def build_record_payload(record: ArxivRecord) -> dict:
    paper_id = normalize_arxiv_paper_id(record.paper_id)
    payload = {
        'id': paper_id,
        'submitter': normalize_submitter(record.submitter),
        'authors': record.authors,
        'title': record.title,
        'comments': record.comments,
        'journal_ref': record.journal_ref,
        'doi': normalize_doi(record.doi),
        'report_no': record.report_no,
        'categories': normalize_categories(record.categories),
        'version': normalize_version(record.version),
        'license': record.license,
        'abstract': record.abstract,
    }
    publish_date = encode_publish_date(record.created)
    if publish_date is not None:
        payload['publish_date'] = publish_date
    return payload


def _dedupe_payloads(payloads: Sequence[dict]) -> List[dict]:
    deduped: Dict[str, dict] = {}
    for payload in payloads:
        record_id = str(payload.get('id') or '').lower()
        if not record_id:
            continue
        deduped[record_id] = payload
    return list(deduped.values())


def _validate_oai_payload(payload: dict) -> None:
    record_id = payload.get('id')
    if not record_id:
        raise ValueError('arXiv OAI payload is missing id')
    if payload.get('publish_date') is None:
        raise ValueError(
            f'arXiv OAI payload for {record_id} is missing publish_date'
        )
    if not payload.get('categories'):
        raise ValueError(
            f'arXiv OAI payload for {record_id} is missing categories'
        )


def _json_payload(payload: dict) -> dict[str, Any]:
    return {
        'id': payload.get('id'),
        'submitter': payload.get('submitter') or '',
        'authors': payload.get('authors') or [],
        'title': payload.get('title') or '',
        'comments': payload.get('comments') or '',
        'journal_ref': payload.get('journal_ref') or '',
        'doi': payload.get('doi') or '',
        'report_no': payload.get('report_no') or '',
        'categories': payload.get('categories') or [],
        'version': payload.get('version') or 1,
        'license': payload.get('license') or '',
        'abstract': payload.get('abstract') or '',
        'publish_date': payload.get('publish_date'),
    }


def parse_arxiv_category_taxonomy_archives(html_text: str) -> List[str]:
    raw_categories = re.findall(
        r'<h4>\s*([a-z0-9-]+(?:\.[a-z0-9-]+)?)\s*<span>',
        html_text or '',
        flags=re.IGNORECASE,
    )
    discovered = {
        category.split('.', 1)[0].strip().lower()
        for category in raw_categories
        if category.strip()
    }
    if not discovered:
        return []

    ordered = [
        archive
        for archive in FALLBACK_ARXIV_ARCHIVES
        if archive in discovered
    ]
    ordered.extend(sorted(discovered.difference(ordered)))
    return ordered


def build_arxiv_rss_url(archives: Sequence[str]) -> str:
    normalized = []
    seen = set()
    for archive in archives:
        value = str(archive or '').strip().lower()
        if not value or value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    if not normalized:
        normalized = list(FALLBACK_ARXIV_ARCHIVES)
    suffix = '+'.join(quote(archive, safe='-.') for archive in normalized)
    return f'{ARXIV_RSS_ENDPOINT}/{suffix}'


def _rss_node_text(node: Optional[ET.Element]) -> str:
    if node is None:
        return ''
    return ' '.join(''.join(node.itertext()).split()).strip()


def _rss_find_text(item: ET.Element, tag: str) -> str:
    return _rss_node_text(item.find(tag))


def _rss_find_ns_text(item: ET.Element, namespace: str, tag: str) -> str:
    return _rss_node_text(item.find(f'{namespace}:{tag}', RSS_NS))


def _extract_rss_abstract(description: str) -> str:
    match = re.search(r'\bAbstract:\s*(.*)$', description or '', re.I | re.S)
    if match:
        return ' '.join(match.group(1).split()).strip()
    return ' '.join((description or '').split()).strip()


def _parse_rss_pub_date(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return parse_arxiv_datetime(value)


def _extract_rss_id_and_version(*values: str) -> tuple[str, int]:
    pattern = re.compile(
        r'(?P<id>\d{4}\.\d{4,5}|[a-z][-a-z]*(?:\.[-a-z]+)?/\d{7})'
        r'(?P<version>v\d+)?',
        flags=re.IGNORECASE,
    )
    for value in values:
        match = pattern.search(str(value or ''))
        if not match:
            continue
        paper_id = match.group('id')
        if match.group('version'):
            paper_id = f"{paper_id}{match.group('version')}"
        base_id, version = _split_arxiv_version_suffix(paper_id)
        return normalize_arxiv_paper_id(base_id), normalize_version(version)
    return '', 1


def parse_arxiv_rss_response(xml_text: str) -> List[ArxivRecord]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise RuntimeError(f'Unable to parse arXiv RSS response: {exc}')

    channel = root.find('channel')
    if channel is None:
        return []

    records: List[ArxivRecord] = []
    for item in channel.findall('item'):
        title = _rss_find_text(item, 'title')
        link = _rss_find_text(item, 'link')
        guid = _rss_find_text(item, 'guid')
        description = _rss_find_text(item, 'description')
        paper_id, version = _extract_rss_id_and_version(guid, link)
        if not paper_id:
            continue
        categories = [
            _rss_node_text(category)
            for category in item.findall('category')
            if _rss_node_text(category)
        ]
        creator = _rss_find_ns_text(item, 'dc', 'creator')
        authors = normalize_authors([
            part.strip()
            for part in creator.split(',')
            if part.strip()
        ])
        records.append(ArxivRecord(
            paper_id=paper_id,
            submitter='',
            title=title,
            abstract=_extract_rss_abstract(description),
            authors=authors,
            comments='',
            journal_ref='',
            doi='',
            report_no='',
            categories=categories,
            license=_rss_find_ns_text(item, 'dc', 'rights'),
            created=_parse_rss_pub_date(_rss_find_text(item, 'pubDate')),
            updated=None,
            version=version,
        ))

    return records


class ArxivRSSWorker:
    dataset_name = 'arxiv_rss'

    def __init__(
        self,
        *,
        interval_seconds: int = ARXIV_RSS_INTERVAL_SECONDS,
        request_rate_limiter=None,
        time_fn=time.monotonic,
        execute_query_fn=execute_query,
        fetch_existing_ids_fn=fetch_existing_ids,
        claim_fn: Callable[..., Awaitable[bool]] = try_claim_worker_task,
        release_claim_fn: Callable[..., Awaitable[None]] = (
            release_worker_claim_safely
        ),
        worker_id: Optional[str] = None,
        lease_seconds: Optional[int] = None,
    ) -> None:
        self.interval_seconds = int(interval_seconds)
        self.request_rate_limiter = (
            request_rate_limiter
            or get_request_rate_limiter(
                ARXIV_OAI_RATE_LIMIT_KEY,
                ARXIV_OAI_MIN_INTERVAL_SECONDS,
            )
        )
        self.time_fn = time_fn
        self.execute_query_fn = execute_query_fn
        self.fetch_existing_ids_fn = fetch_existing_ids_fn
        self.claim_fn = claim_fn
        self.release_claim_fn = release_claim_fn
        self.worker_id = worker_id or str(uuid4())
        self.claim_key = 'rss:arxiv'
        self.claim_type = 'rss:arxiv'
        self.claim_lease_seconds = int(lease_seconds or self.interval_seconds)
        self.archives: Optional[List[str]] = None
        self.next_run_at = 0.0

    async def fetch_text(self, url: str) -> str:
        response = await self.request_rate_limiter.get(
            url,
            params={},
            headers=ARXIV_RSS_HEADERS,
            timeout=ARXIV_RSS_REQUEST_TIMEOUT,
        )
        if response.status_code == 429:
            await delay_upstream_start_slot(
                self.request_rate_limiter.key,
                ARXIV_RSS_TOO_MANY_REQUESTS_BACKOFF_SECONDS,
                message=f'arXiv RSS returned 429 for {url}',
            )
        response.raise_for_status()
        return response.text

    async def load_archives(self) -> List[str]:
        if self.archives is not None:
            return self.archives
        try:
            html_text = await self.fetch_text(ARXIV_CATEGORY_TAXONOMY_URL)
            archives = parse_arxiv_category_taxonomy_archives(html_text)
            if not archives:
                raise RuntimeError('category taxonomy returned no archives')
            self.archives = archives
            logger.info(
                'Loaded arXiv RSS archives from taxonomy: %s',
                ', '.join(archives),
            )
        except Exception as exc:
            self.archives = list(FALLBACK_ARXIV_ARCHIVES)
            logger.warning(
                'Falling back to built-in arXiv RSS archives: %s',
                exc,
            )
        return self.archives

    def build_payloads(self, records: Sequence[ArxivRecord]) -> tuple[List[dict], int]:
        payloads = []
        skipped_invalid = 0
        for record in records:
            try:
                payload = build_record_payload(record)
                _validate_oai_payload(payload)
                payloads.append(payload)
            except Exception as exc:
                skipped_invalid += 1
                logger.warning(
                    'Skipping arXiv RSS record %s due to %s',
                    record.paper_id,
                    exc,
                )
        return _dedupe_payloads(payloads), skipped_invalid

    async def insert_new_payloads(self, payloads: Sequence[dict]) -> tuple[int, int]:
        if not payloads:
            return 0, 0
        existing = await self.fetch_existing_ids_fn([
            str(payload['id']) for payload in payloads
        ])
        new_payloads = [
            payload for payload in payloads
            if str(payload['id']).lower() not in existing
        ]
        if not new_payloads:
            return 0, len(payloads)
        rows = [_json_payload(payload) for payload in new_payloads]
        if GlobalConfig.DRYRUN:
            for row in rows:
                logger.info(
                    '[Dryrun] Prepared arXiv RSS insert payload %s',
                    json.dumps(row, ensure_ascii=False),
                )
            return len(rows), len(payloads) - len(rows)
        await self.execute_query_fn(
            build_insert_arxiv_metadata_sql(table_name=ARXIV_TABLE_NAME),
            (json.dumps(rows, ensure_ascii=False),),
        )
        return len(rows), len(payloads) - len(rows)

    async def run_cycle(self) -> Optional[dict]:
        now = self.time_fn()
        if now < self.next_run_at:
            return None

        claimed = False
        release_claim = False
        if not GlobalConfig.DRYRUN:
            claimed = await self.claim_fn(
                task_key=self.claim_key,
                task_type=self.claim_type,
                worker_id=self.worker_id,
                lease_seconds=self.claim_lease_seconds,
            )
            if not claimed:
                self.next_run_at = (
                    self.time_fn()
                    + max(1.0, ARXIV_OAI_MIN_INTERVAL_SECONDS)
                )
                return None

        stats = {
            'feeds': 0,
            'fetched': 0,
            'deduped': 0,
            'inserted': 0,
            'updated': 0,
            'skipped': 0,
            'skipped_existing': 0,
            'skipped_invalid': 0,
            'deferred': 0,
            'errors': 0,
        }
        try:
            archives = await self.load_archives()
            feed_url = build_arxiv_rss_url(archives)
            logger.info('Fetching arXiv RSS feed url=%s', feed_url)
            xml_text = await self.fetch_text(feed_url)
            stats['feeds'] = 1
            records = parse_arxiv_rss_response(xml_text)
            stats['fetched'] = len(records)
            payloads, skipped_invalid = self.build_payloads(records)
            stats['deduped'] = len(payloads)
            stats['skipped_invalid'] = skipped_invalid
            inserted, skipped_existing = await self.insert_new_payloads(
                payloads,
            )
            stats['inserted'] = inserted
            stats['skipped_existing'] = skipped_existing
            stats['skipped'] = skipped_existing + skipped_invalid
            self.next_run_at = self.time_fn() + self.interval_seconds
            logger.info('arXiv RSS cycle finished: %s', stats)
        except UpstreamBusyError:
            release_claim = True
            stats['deferred'] = 1
            self.next_run_at = (
                self.time_fn() + max(1.0, ARXIV_OAI_MIN_INTERVAL_SECONDS)
            )
            logger.info('Deferred arXiv RSS cycle due to upstream gate.')
        except Exception as exc:
            release_claim = True
            stats['errors'] = 1
            self.next_run_at = self.time_fn() + 300
            logger.error('Error processing arXiv RSS cycle: %s', exc)
        finally:
            # RSS has no shared progress cursor. On success, keep the claim
            # until its lease expires so other replicas do not repeat the same
            # hourly poll immediately after this one finishes.
            if claimed and release_claim:
                await self.release_claim_fn(
                    task_key=self.claim_key,
                    worker_id=self.worker_id,
                )

        return {
            'dataset': self.dataset_name,
            'stats': stats,
            'operations': [],
            'active': True,
        }


class ArxivOAIHarvester(BaseOAIHarvester[ArxivRecord]):
    def __init__(self) -> None:
        super().__init__(
            dataset_name=ARXIV_DATASET,
            oai_endpoint=OAI_ENDPOINT,
            harvest_start_date=HARVEST_START_DATE,
            metadata_prefix='arXiv',
            request_timeout=REQUEST_TIMEOUT,
            sleep_seconds=SLEEP_SECONDS,
            logger=logger,
            debug_prefix='ArXivOAI',
            request_rate_limit_key=ARXIV_OAI_RATE_LIMIT_KEY,
            request_min_interval_seconds=ARXIV_OAI_MIN_INTERVAL_SECONDS,
        )
        self._raw_supplement_cache: Dict[date, Dict[str, ArxivRawSupplement]] = {}

    def parse_oai_response(self, xml_text: str) -> Tuple[List[ArxivRecord], Optional[str]]:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise RuntimeError(f'Unable to parse OAI response: {exc}')

        error = root.find('oai:error', OAI_NS)
        if error is not None:
            code = error.get('code', 'unknown')
            message = error.text or ''
            if code == 'noRecordsMatch':
                return [], None
            raise RuntimeError(f'OAI error {code}: {message.strip()}')

        list_records = root.find('oai:ListRecords', OAI_NS)
        if list_records is None:
            return [], None

        records: List[ArxivRecord] = []
        for record_node in list_records.findall('oai:record', OAI_NS):
            header = record_node.find('oai:header', OAI_NS)
            if header is None or header.get('status') == 'deleted':
                continue
            metadata = record_node.find('oai:metadata', OAI_NS)
            if metadata is None:
                continue
            arxiv_node = metadata.find('arxiv:arXiv', ARXIV_NS)
            if arxiv_node is None:
                continue
            paper_id = _clean_text(arxiv_node.find('arxiv:id', ARXIV_NS))
            if not paper_id:
                continue
            title = _clean_text(arxiv_node.find('arxiv:title', ARXIV_NS))
            abstract = _clean_text(arxiv_node.find('arxiv:abstract', ARXIV_NS))
            authors = [
                _parse_author(author)
                for author in arxiv_node.findall('arxiv:authors/arxiv:author', ARXIV_NS)
            ]
            authors = normalize_authors(authors)
            comments = _clean_text(arxiv_node.find('arxiv:comments', ARXIV_NS))
            journal_ref = _clean_text(
                arxiv_node.find('arxiv:journal-ref', ARXIV_NS))
            doi = _clean_text(arxiv_node.find('arxiv:doi', ARXIV_NS))
            report_no = _clean_text(
                arxiv_node.find('arxiv:report-no', ARXIV_NS))
            license_url = _clean_text(
                arxiv_node.find('arxiv:license', ARXIV_NS))
            categories_raw = _clean_text(
                arxiv_node.find('arxiv:categories', ARXIV_NS))
            categories = [cat.strip()
                          for cat in categories_raw.split() if cat.strip()]
            created_text = _clean_text(
                arxiv_node.find('arxiv:created', ARXIV_NS))
            updated_text = _clean_text(
                arxiv_node.find('arxiv:updated', ARXIV_NS))
            created_dt = parse_arxiv_datetime(created_text)
            updated_dt = parse_arxiv_datetime(updated_text)
            version = extract_version(arxiv_node)
            records.append(ArxivRecord(
                paper_id=paper_id,
                submitter='',
                title=title,
                abstract=abstract,
                authors=authors,
                comments=comments,
                journal_ref=journal_ref,
                doi=doi,
                report_no=report_no,
                categories=categories,
                license=license_url,
                created=created_dt,
                updated=updated_dt,
                version=version,
            ))

        resumption_node = list_records.find('oai:resumptionToken', OAI_NS)
        if resumption_node is not None:
            token_text = (resumption_node.text or '').strip()
            if token_text:
                logger.info(
                    'Received resumption token for %s: %s',
                    records[0].paper_id if records else 'n/a',
                    token_text,
                )
                if GlobalConfig.DRYRUN:
                    print('[Dryrun] Received resumption token', json.dumps({
                        'token': token_text,
                        'harvest_date': records[0].paper_id if records else None,
                    }, ensure_ascii=False))
                return records, token_text
        return records, None

    def parse_raw_oai_response(
        self,
        xml_text: str,
    ) -> Tuple[Dict[str, ArxivRawSupplement], Optional[str]]:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise RuntimeError(f'Unable to parse arXivRaw OAI response: {exc}')

        error = root.find('oai:error', OAI_NS)
        if error is not None:
            code = error.get('code', 'unknown')
            message = error.text or ''
            if code == 'noRecordsMatch':
                return {}, None
            raise RuntimeError(
                f'arXivRaw OAI error {code}: {message.strip()}'
            )

        list_records = root.find('oai:ListRecords', OAI_NS)
        if list_records is None:
            return {}, None

        supplements: Dict[str, ArxivRawSupplement] = {}
        for record_node in list_records.findall('oai:record', OAI_NS):
            header = record_node.find('oai:header', OAI_NS)
            if header is None or header.get('status') == 'deleted':
                continue
            metadata = record_node.find('oai:metadata', OAI_NS)
            if metadata is None:
                continue
            raw_node = metadata.find('raw:arXivRaw', ARXIV_RAW_NS)
            if raw_node is None:
                continue
            paper_id = _clean_text(raw_node.find('raw:id', ARXIV_RAW_NS))
            if not paper_id:
                continue
            paper_id = normalize_arxiv_paper_id(paper_id)
            submitter = normalize_submitter(
                _clean_text(raw_node.find('raw:submitter', ARXIV_RAW_NS))
            )
            version = extract_raw_version(raw_node)
            supplements[paper_id] = ArxivRawSupplement(
                submitter=submitter,
                version=version,
            )

        resumption_node = list_records.find('oai:resumptionToken', OAI_NS)
        if resumption_node is not None:
            token_text = (resumption_node.text or '').strip()
            if token_text:
                return supplements, token_text
        return supplements, None

    def build_raw_oai_params(
        self,
        harvest_date: date,
        resumption_token: str = '',
    ) -> dict:
        if resumption_token:
            return {
                'verb': 'ListRecords',
                'resumptionToken': resumption_token,
            }
        day = harvest_date.isoformat()
        return {
            'verb': 'ListRecords',
            'from': day,
            'until': day,
            'metadataPrefix': 'arXivRaw',
        }

    async def fetch_raw_supplements(
        self,
        harvest_date: date,
    ) -> Dict[str, ArxivRawSupplement]:
        cached = self._raw_supplement_cache.get(harvest_date)
        if cached is not None:
            return cached

        supplements: Dict[str, ArxivRawSupplement] = {}
        token = ''
        while True:
            params = self.build_raw_oai_params(harvest_date, token)
            logger.info(
                'Fetching arXivRaw supplements date=%s token=%s',
                harvest_date,
                token or '',
            )
            response = await self.request_rate_limiter.get(
                self.oai_endpoint,
                params=params,
                headers=HEADERS,
                timeout=self.request_timeout,
            )
            if response.status_code == 404 and 'noRecordsMatch' in response.text:
                break
            response.raise_for_status()
            page_supplements, next_token = self.parse_raw_oai_response(
                response.text
            )
            supplements.update(page_supplements)
            if not next_token:
                break
            token = next_token

        self._raw_supplement_cache[harvest_date] = supplements
        return supplements

    async def enrich_records(
        self,
        records: List[ArxivRecord],
        task,
    ) -> List[ArxivRecord]:
        if not records:
            return records
        try:
            supplements = await self.fetch_raw_supplements(task.harvest_date)
        except UpstreamBusyError:
            logger.info(
                'Skipping optional arXivRaw supplements date=%s because '
                'the upstream gate is busy.',
                task.harvest_date,
            )
            return records
        for record in records:
            paper_id = normalize_arxiv_paper_id(record.paper_id)
            supplement = supplements.get(paper_id)
            if not supplement:
                continue
            if supplement.submitter:
                record.submitter = supplement.submitter
            if supplement.version:
                record.version = supplement.version
        return records

    async def persist_records(
        self,
        records: List[ArxivRecord],
        operations: Optional[List[dict]] = None,
    ) -> Tuple[int, int, int]:
        if not records:
            return 0, 0, 0

        payloads = _dedupe_payloads(
            [build_record_payload(record) for record in records]
        )
        for payload in payloads:
            _validate_oai_payload(payload)

        if GlobalConfig.DRYRUN:
            for payload in payloads:
                print(
                    '[Dryrun] Prepared arXiv OAI upsert payload',
                    json.dumps(payload, ensure_ascii=False),
                )
                if operations is not None:
                    operations.append({
                        'action': 'upsert_arxiv_oai_metadata',
                        'payload': payload,
                    })
            return len(payloads), 0, 0

        existing = await fetch_existing_ids(
            [str(payload['id']) for payload in payloads]
        )
        await self.upsert_metadata_payloads(payloads)
        inserted = sum(
            1 for payload in payloads
            if str(payload['id']).lower() not in existing
        )
        updated = len(payloads) - inserted
        return inserted, updated, 0

    async def upsert_metadata_payloads(
        self,
        payloads: Sequence[dict],
    ) -> None:
        rows = [_json_payload(payload) for payload in payloads]
        if not rows:
            return
        await execute_query(
            build_upsert_arxiv_metadata_sql(
                table_name=ARXIV_TABLE_NAME,
            ),
            (json.dumps(rows, ensure_ascii=False),),
        )

    def serialize_record(self, record: ArxivRecord) -> dict:
        return record_to_dict(record)

    def log_task_complete(self, stats: dict) -> None:
        log_fn = logger.debug if GlobalConfig.DRYRUN else logger.info
        log_fn(
            'Harvest complete date=%s fetched=%s inserted=%s updated=%s '
            'skipped=%s iterations=%s',
            stats.get('harvest_date'),
            stats.get('fetched'),
            stats.get('inserted'),
            stats.get('updated'),
            stats.get('skipped'),
            stats.get('iterations'),
        )




# ---------------------------------------------------------------------------
# ArXiv retrieval and document access

ARXIV_SCHEMA = SCHEMA
ARXIV_VECTOR_COLUMN = "vector"
ARXIV_TITLE_ABSTRACT_BM25_INDEX_NAME = index_name(
    'data_arxiv__title_abstract__field_aware_bm25_idx'
)
ARXIV_HYBRID_BM25_FIELDS = ['title', 'abstract']
ARXIV_HYBRID_BM25_FIELD_WEIGHTS = [2.0, 1.0]
ARXIV_HYBRID_VECTOR_CANDIDATE_K = 300
ARXIV_HYBRID_BM25_CANDIDATE_K = 300
# arXiv benefits from a slightly stronger recency prior because new
# preprints often supersede earlier drafts and discussions quickly.
ARXIV_SEMANTIC_WEIGHT = 0.9
ARXIV_RECENCY_WEIGHT = 0.1
ARXIV_RECENCY_WINDOW_DAYS = max(30, 365 * SCORING_YEAR_RANGE)

# data features
MAX_CITATION_COUNT = 50
DEFAULT_DATE_RANGE_START = 0
DEFAULT_DATE_RANGE_END = 99999999
MIN_DATE_RANGE = 0
MAX_DATE_RANGE = 99999999

def template_filter(
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    return build_arxiv_filter_sql(
        categories=assert_categories(categories),
        organizations=assert_organizations(organizations),
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        min_date_range=MIN_DATE_RANGE,
        max_date_range=MAX_DATE_RANGE,
    )

def template_hybrid_search_arxiv(
    table_name: str,
    vector: Optional[str],
    keywords: Sequence[str],
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE,
    final_k: int = SUB_QUERY_COUNT,
) -> tuple:
    hybrid_sql, hybrid_values = build_hybrid_search_arxiv_sql(
        table_name=table_name,
        vector_column=ARXIV_VECTOR_COLUMN,
        bm25_index_name=ARXIV_TITLE_ABSTRACT_BM25_INDEX_NAME,
        bm25_fields=ARXIV_HYBRID_BM25_FIELDS,
        bm25_field_weights=ARXIV_HYBRID_BM25_FIELD_WEIGHTS,
        vector_candidate_k=ARXIV_HYBRID_VECTOR_CANDIDATE_K,
        bm25_candidate_k=ARXIV_HYBRID_BM25_CANDIDATE_K,
        hybrid_vector_component_sql=ARXIV_HYBRID_VECTOR_COMPONENT_SQL,
        hybrid_bm25_component_sql=ARXIV_HYBRID_BM25_COMPONENT_SQL,
        vector_only_sim_sql=ARXIV_VECTOR_ONLY_SIM_SQL,
        vector_only_component_sql=ARXIV_VECTOR_ONLY_COMPONENT_SQL,
        semantic_score_max=HYBRID_SEMANTIC_SCORE_MAX,
        semantic_weight=ARXIV_SEMANTIC_WEIGHT,
        recency_weight=ARXIV_RECENCY_WEIGHT,
        recency_window_days=ARXIV_RECENCY_WINDOW_DAYS,
        vector=vector,
        keywords=keywords,
        categories=assert_categories(categories),
        organizations=assert_organizations(organizations),
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        min_date_range=MIN_DATE_RANGE,
        max_date_range=MAX_DATE_RANGE,
        final_k=final_k,
    )
    return build_enriched_arxiv_search_sql(
        hybrid_sql=hybrid_sql,
        hybrid_values=hybrid_values,
        table_name=table_name,
        organization_table_name=ARXIV_ORGANIZATION_TABLE_NAME,
    )


def template_fetch_arxiv_paper_info(ids: list, id_type) -> tuple:
    return build_fetch_arxiv_paper_info_sql(
        table_name=ARXIV_TABLE_NAME,
        ids=ids,
        id_type=id_type,
    )


async def get_organization_names_by_keys(
    ror_ids: Sequence[str],
    nk_ids: Sequence[str],
) -> tuple[dict[str, str], dict[str, str]]:
    if not ror_ids and not nk_ids:
        return {}, {}

    rows = await execute_query(
        f"""
        SELECT ror_id, nk_id, name
        FROM {ARXIV_ORGANIZATION_TABLE_NAME}
        WHERE ror_id = ANY(%s::text[])
        OR nk_id = ANY(%s::text[])
        """.strip(),
        (list(ror_ids), list(nk_ids)),
    )
    ror_names = {
        row['ror_id']: row['name']
        for row in rows
        if row.get('ror_id') and row.get('name')
    }
    nk_names = {
        row['nk_id']: row['name']
        for row in rows
        if row.get('nk_id') and row.get('name')
    }
    return ror_names, nk_names


async def get_arxiv_knowledge_cutoff_date() -> Optional[str]:
    """Return the latest publication date available in arxiv as YYYY-MM-DD."""
    sql = f"SELECT MAX(publish_date) AS cutoff FROM {ARXIV_TABLE_NAME}"
    result = await execute_query(sql, ())
    cutoff_value = result[0]['cutoff'] if result else None
    if not cutoff_value:
        return None
    try:
        cutoff_int = int(cutoff_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid publish_date value: {cutoff_value}") from exc
    digits = f'{cutoff_int:08d}'
    year = int(digits[:4])
    month = int(digits[4:6])
    day = int(digits[6:8])
    if month < 0 or month > 12:
        raise ValueError(
            f"Invalid month extracted from publish_date: {cutoff_int}")
    if day < 0 or day > 31:
        raise ValueError(
            f'Invalid day extracted from publish_date: {cutoff_int}'
        )
    return f'{year:04d}-{month:02d}-{day:02d}'


def assert_categories(categories: Optional[list[str]] = None) -> list[str]:
    res = {}
    for c in categories or []:
        if not isinstance(c, str):
            raise ValueError(
                f"Category must be a list[str] (https://arxiv.org/category_taxonomy): {c}")
        if re.match(r'^[a-zA-Z0-9]+(?:[.-][a-zA-Z0-9]+)*$', c):
            res[c] = True
    return list(res.keys())


def assert_organizations(organizations: Optional[list[str]] = None) -> list[str]:
    res = {}
    for o in organizations or []:
        if not isinstance(o, str):
            raise ValueError(f"Organization must be a list[str]: {o}")
        res[unaccent(o).lower()] = True
    return list(res.keys())


def format_arxiv_publish_date(publish_date: Optional[int]) -> str:
    if not publish_date:
        return '0000-00-00'
    try:
        digits = f'{int(publish_date):08d}'
        year = digits[:4]
        month = digits[4:6]
        day = digits[6:8]
        return f'{year}-{month}-{day}'
    except Exception:
        return '0000-00-00'


def _parse_version_number(version: object) -> Optional[int]:
    if version is None:
        return None
    if isinstance(version, int):
        number = version
    else:
        version_text = str(version).strip()
        if version_text.startswith(('v', 'V')):
            version_text = version_text[1:]
        if not version_text.isdigit():
            return None
        number = int(version_text)
    if 1 <= number <= 32767:
        return number
    return None


def normalize_version(
    version: Optional[Union[Sequence[object], object]],
) -> int:
    if isinstance(version, Sequence) and not isinstance(
        version,
        (str, bytes, bytearray),
    ):
        parsed = [
            value
            for item in version
            if (value := _parse_version_number(item)) is not None
        ]
        return max(parsed) if parsed else 1
    return _parse_version_number(version) or 1


def normalize_versions(
    versions: Optional[Union[Sequence[object], object]],
) -> List[str]:
    version = normalize_version(versions)
    return [f'v{i}' for i in range(1, version + 1)]


def pack_arxiv_meta(meta: dict) -> dict:
    paper_id = str(meta.get('id') or '').strip()
    id = f'arXiv:{paper_id}' if paper_id else ''
    url_source = f"https://arxiv.org/abs/{paper_id}" if paper_id else ''
    url_pdf = build_arxiv_pdf_url(paper_id) if paper_id else ''
    base_url = get_public_base_url()
    url_identifier = f'arXiv:{quote(paper_id, safe="")}' if paper_id else ''
    url = f"{base_url}/documents/{url_identifier}" if id else ''
    url_markdown = f"{base_url}/api/markdown/plain/{url_identifier}" if id else ''
    return pack_document_meta({
        'id': id,
        'doi': normalize_doi(meta.get('doi')),
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': meta.get('organizations') or [],
        'categories': meta.get('categories') or [],
        'publish_date': format_arxiv_publish_date(meta.get('publish_date')),
        'journal': meta.get('journal_ref') or '',
        'license': meta.get('license') or '',
        'url': url,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'citation_count': meta.get('citation_count') or 0,
    }, {
        'submitter': normalize_submitter(meta.get('submitter')),
        'report_no': meta.get('report_no') or '',
        'versions': normalize_versions(meta.get('version') or 1),
        'url_pdf': url_pdf,
        'comments': meta.get('comments') or '',
    })


async def get_arxiv_source_meta_by_id(identifier: str) -> Optional[dict]:
    """
    Fetch arXiv paper metadata using the official arXiv API (http://export.arxiv.org/api/query).
    Supports unified identifiers like arxiv:2501.01234.
    """
    try:
        source, id_type, id_value = parse_identifier(identifier)
        if source != 'arxiv':
            print(f"Invalid source for arXiv fetch: {source}")
            return None
        if id_type != 'id':
            print(f"Unsupported arXiv source fetch identifier type: {id_type}")
            return None
    except ValueError as e:
        print(f"Identifier parsing error: {e}")
        return None

    paper_id = str(id_value)
    query_cache_key = {
        "dataset": "source:arxiv",
        "query": f"arxiv:{paper_id}",
    }

    cached_result = await query_cache_async(query_cache_key)
    if cached_result:
        return cached_result

    url = f"http://export.arxiv.org/api/query?id_list={paper_id}"
    print(f"Fetching arXiv meta from API: {url}")
    xml_data = await download_resource(
        url,
        rate_limit_key=ARXIV_API_RATE_LIMIT_KEY,
        rate_limit_seconds=ARXIV_OAI_MIN_INTERVAL_SECONDS,
    )
    if not xml_data:
        return None

    try:
        if isinstance(xml_data, bytes):
            xml_data = xml_data.decode('utf-8')

        ns = {'atom': 'http://www.w3.org/2005/Atom',
              'arxiv': 'http://arxiv.org/schemas/atom'}

        root = ET.fromstring(xml_data)
        entry = root.find('atom:entry', ns)

        if entry is None:
            print(f"No entry found for paper_id: {paper_id}")
            return None

        def get_text(elem_name, default=""):
            node = entry.find(elem_name, ns)
            return node.text.strip() if node is not None and node.text else default

        title = get_text('atom:title').replace('\n', ' ')
        summary = get_text('atom:summary').replace('\n', ' ')
        published = get_text('atom:published')

        authors = []
        for author in entry.findall('atom:author', ns):
            name = author.find('atom:name', ns)
            if name is not None and name.text:
                authors.append(name.text.strip())

        journal_ref = get_text('arxiv:journal_ref')
        doi = normalize_doi(get_text('arxiv:doi'))
        comments = get_text('arxiv:comment')

        categories = []
        for cat in entry.findall('atom:category', ns):
            term = cat.attrib.get('term')
            if term:
                categories.append(term)

        publish_date = 0
        if published:
            try:
                dt = datetime.fromisoformat(published.replace('Z', '+00:00'))
                publish_date = (
                    dt.year * 10000 + dt.month * 100 + dt.day
                )
            except Exception as e:
                print(f"Error parsing date {published}: {e}")

        pdf_url = ""
        license_url = ""
        for link in entry.findall('atom:link', ns):
            title_attr = link.attrib.get('title')
            rel_attr = link.attrib.get('rel')
            href_attr = link.attrib.get('href')

            if title_attr == 'pdf' and rel_attr == 'related':
                pdf_url = href_attr
            elif title_attr == 'license':
                license_url = href_attr

        if not pdf_url:
            pdf_url = f"https://arxiv.org/pdf/{paper_id}.pdf"

        meta = {
            'id': paper_id,
            'doi': doi,
            'title': title,
            'abstract': summary,
            'introduction': '',
            'authors': authors,
            'organizations': [],
            'categories': categories,
            'publish_date': publish_date,
            'journal_ref': journal_ref,
            'license': license_url,
            'citation_count': 0,
            'submitter': '',
            'report_no': '',
            'version': 1,
            'pdf_url': pdf_url,
            'comments': comments
        }

        packed_meta = pack_arxiv_meta(meta)

        # Override fields to match system conventions for API-sourced items
        base_url = get_public_base_url()
        unified_id = f"arXiv:{paper_id}"
        url_identifier = f'arXiv:{quote(paper_id, safe="")}'

        packed_meta['id'] = unified_id
        packed_meta['url'] = f"{base_url}/documents/{url_identifier}"
        packed_meta['url_markdown'] = (
            f"{base_url}/api/markdown/plain/{url_identifier}"
        )

        print(f'✈️ OTF arXiv Meta fetched: {unified_id}')
        await upsert_cache_async(query_cache_key, packed_meta)
        return packed_meta

    except Exception as e:
        print(f"Error parsing arXiv API response: {e}")
        import traceback
        traceback.print_exc()
        return None


async def get_arxiv_paper_info_by_id(
    ids: Union[list[str], tuple[str], str],
    raw: bool = False
):
    multiple = isinstance(ids, (list, tuple))
    if not multiple:
        ids = [ids]
    if len(ids) == 0:
        return []
    id_type = 'id'
    normalized_ids = []
    for item in ids:
        item_text = str(item)
        source_prefix = item_text.split(':', 1)[0].lower()
        if source_prefix in {'arxiv', 'doi'}:
            source, parsed_id_type, parsed_id = parse_identifier(item_text)
            if source == 'doi':
                parsed_id_type = 'doi'
            normalized_ids.append(parsed_id)
            id_type = parsed_id_type
        else:
            normalized_ids.append(normalize_arxiv_paper_id(item_text))
    ids = normalized_ids
    sql, values = template_fetch_arxiv_paper_info(ids, id_type)
    res = await execute_query(sql, values)
    org_ror_ids: set[str] = set()
    org_nk_ids: set[str] = set()
    for r in res:
        r['categories'] = normalize_categories(r.get('categories') or [])
        r['introduction'] = r['introduction'] or ''
        org_ror_ids.update(str(value) for value in r.get('orgs_ror') or [])
        org_nk_ids.update(str(value) for value in r.get('orgs_nk') or [])
    ror_names, nk_names = await get_organization_names_by_keys(
        sorted(org_ror_ids),
        sorted(org_nk_ids),
    )
    for r in res:
        organizations: list[str] = []
        for org_id in r.get('orgs_ror') or []:
            name = ror_names.get(str(org_id))
            if name and name not in organizations:
                organizations.append(name)
        for org_id in r.get('orgs_nk') or []:
            name = nk_names.get(str(org_id))
            if name and name not in organizations:
                organizations.append(name)
        r['organizations'] = organizations
    if not raw:
        res = [pack_arxiv_meta(r) for r in res]
    res = res if multiple else (res[0] if res else None)
    if res is None and not multiple and id_type == 'id':
        res = await get_arxiv_source_meta_by_id(f'arxiv:{ids[0]}')
    return res


class QueryConfigurationArxiv(BaseModel):
    refine_query: bool = False
    rerank: bool = False
    categories: Optional[list[str]] = None
    organizations: Optional[list[str]] = None
    date_range_start: int = MIN_DATE_RANGE
    date_range_end: int = MAX_DATE_RANGE
    refresh: SkipJsonSchema[bool] = False
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "refine_query": False,
                "rerank": False,
                "categories": ["cs.AI", "cs.LG"],
                "organizations": ["NVIDIA", "Google"],
                "date_range_start": 198905,
                "date_range_end": 198907
            }
        }
    )

def normalize_date_range(date_range, *, is_start: bool) -> int:
    digits = ''.join(ch for ch in str(date_range) if ch.isdigit())
    if not digits:
        raise ValueError(f'Invalid date range: {date_range}')
    if len(digits) == 4:
        year = int(digits)
        return year * 10000 if is_start else year * 10000 + 1231
    if len(digits) == 6:
        year = int(digits[:4])
        month = int(digits[4:6])
        if month < 1 or month > 12:
            raise ValueError(f'Invalid date range: {date_range}')
        if is_start:
            return year * 10000 + month * 100
        last_day = calendar.monthrange(year, month)[1]
        return year * 10000 + month * 100 + last_day
    if len(digits) == 8:
        return int(digits)
    return int(digits)


def fix_date_range(date_range) -> int:
    return normalize_date_range(date_range, is_start=True)



async def query_arxiv(
    topic: str | list[str],
    max_results=DEFAULT_RESULTS,
    config=None,
    agent_request=False,
    debug=False,
):
    print('QUERY ARXIV: Input ================================================')
    if config is None:
        config = QueryConfigurationArxiv()
    elif isinstance(config, dict):
        config = QueryConfigurationArxiv(**config)
    else:
        config = config.model_copy(deep=True)
    print(topic, max_results, config)

    max_results = min(max_results, MAX_RESULTS)
    if agent_request:
        print('🤖  Call from agent request.')
    if config.date_range_start:
        config.date_range_start = normalize_date_range(
            config.date_range_start,
            is_start=True,
        )
    if config.date_range_end:
        config.date_range_end = normalize_date_range(
            config.date_range_end,
            is_start=False,
        )
    query_cache_key = {
        'dataset': 'arxiv',
        'topic': topic,
        'config': config.model_dump(),
    }
    del query_cache_key['config']['refresh']
    if config.refresh:
        print(f'🔍 Skipping query cache: {query_cache_key}')
    else:
        cached_result = await query_cache_async(query_cache_key, pack_arxiv_meta)
        if cached_result:
            request_markdown_priority_for_documents_soon(cached_result)
            return cached_result

    if isinstance(topic, str) and config.refine_query:
        print('> Refining query...')
        topic_items = await refine_query(topic)
    else:
        topic_items = normalize_topic_items(topic)
    query_text = topic_query_text(topic_items)
    bm25_keywords = topic_items
    print('Parsed query: ', {
        'items': topic_items,
        'query_text': query_text,
    })
    query_vector = None
    try:
        query_vector = await text_encode(query_text, query=True)
    except Exception as exc:
        print(
            '⚠️ arXiv vector embedding unavailable, '
            f'continuing with lexical retrieval only: {exc}'
        )
    rerank_input_limit = get_rerank_input_limit(max_results)
    sql, values = template_hybrid_search_arxiv(
        ARXIV_TABLE_NAME,
        query_vector,
        bm25_keywords,
        categories=config.categories,
        organizations=config.organizations,
        date_range_start=config.date_range_start,
        date_range_end=config.date_range_end,
        final_k=rerank_input_limit,
    )
    if debug:
        print('[DEBUG] Hybrid SQL:')
        print(sql)
        print('[DEBUG] Hybrid SQL values:')
        print(values)
    m_res_intermediate = await execute_query(sql, values, access_mode='read')
    for row in m_res_intermediate:
        row['categories'] = normalize_categories(row.get('categories') or [])
        row['introduction'] = row.get('introduction') or ''
        row['organizations'] = row.get('organizations') or []

    rerank_success = False
    if config.rerank and len(m_res_intermediate) > 1:
        print('> Reranking...')
        print('> Input size: ', len(m_res_intermediate))
        try:
            scores = await rerank(query_text, ['\n'.join([
                f"Title: {row['title']}",
                f"Abstract: {row['abstract'][:1024]}",
                f"Introduction: {row['introduction'][:1024]}",
            ]) for row in m_res_intermediate])
            for idx, score in enumerate(scores):
                m_res_intermediate[idx]['rank_score'] = score
            rerank_success = True
        except Exception as exc:
            print(f'Error: {exc}')
    if not rerank_success:
        for row in m_res_intermediate:
            row['rank_score'] = row['fusion_score']
    m_res_final = sorted(
        m_res_intermediate,
        key=lambda row: row['rank_score'],
        reverse=True,
    )[:max_results]

    if m_res_final:
        print('Final Results:')
        print(
            f"{'ID':<14}   {'Vector':<8}   {'BM25':<8}   {'Fusion':<8}   "
            f"{'Rank':<8}   {'Title':<30}   {'URL':<40}   {'Text':<47}"
        )
        print('-' * 180)
        for row in m_res_final:
            distance = pack_max_score((row.get('vector_distance'),))
            bm25_score = pack_max_score((row.get('bm25_score'),))
            fusion_score = pack_max_score((row.get('fusion_score'),))
            rank_score = pack_max_score((row.get('rank_score'),))
            title = (
                f"{row['title'][:27]}..."
                if len(row['title']) >= 30 else row['title']
            )
            url_pdf = build_arxiv_pdf_url(row['id'])
            url = f"{url_pdf[:37]}..." if len(url_pdf) >= 40 else url_pdf
            text = '\n'.join(
                [row['abstract'], row['introduction']]
            ).replace('\n', ' ')
            start = max(0, (len(text) - 47) // 2)
            text_display = (
                f"...{text[start:start + 41]}..."
                if len(text) > 47 else text
            )
            print(
                f"{row['id']:<14}   {distance:<8}   {bm25_score:<8}   "
                f"{fusion_score:<8}   {rank_score:<8}   {title:<30}   "
                f"{url:<40}   {text_display:<50}"
            )
        await upsert_cache_async(query_cache_key, m_res_final, debug=debug)
    else:
        m_res_final = []
    packed_results = pack_resp_for_agent(m_res_final, pack_arxiv_meta)
    request_markdown_priority_for_documents_soon(packed_results)
    return packed_results


DATA_URL_RE = re.compile(
    r'^data:(?P<mime>[^;,]+)?(?P<encoding>;base64)?,(?P<data>.*)$',
    re.IGNORECASE | re.DOTALL,
)


def _decode_image_data_url(src: str) -> tuple[bytes, str]:
    match = DATA_URL_RE.match(src)
    if not match:
        raise ValueError('Invalid image data URL.')

    mime = match.group('mime') or 'application/octet-stream'
    payload = match.group('data') or ''
    if match.group('encoding'):
        return base64.b64decode(payload), mime
    return unquote_to_bytes(payload), mime


def _guess_image_extension(content_type: str, src: str) -> str:
    mime = content_type.split(';', 1)[0].strip().lower()
    ext = mimetypes.guess_extension(mime) if mime else None
    if ext:
        ext = ext.lstrip('.')
    else:
        path_ext = os.path.splitext(urlsplit(src).path)[1].lower()
        ext = path_ext.lstrip('.') or 'bin'

    if ext in ('jpe', 'jpeg'):
        return 'jpg'
    if ext == 'svg+xml':
        return 'svg'
    return ext


def _image_content_type(content_type: str, ext: str) -> str:
    mime = content_type.split(';', 1)[0].strip().lower()
    if mime.startswith('image/'):
        return mime
    if ext == 'jpg':
        return 'image/jpeg'
    if ext == 'svg':
        return 'image/svg+xml'
    if ext in ('png', 'gif', 'webp'):
        return f'image/{ext}'
    return 'application/octet-stream'


async def _load_arxiv_image_bytes(
    src: str,
    *,
    timeout: Union[float, tuple] = ARXIV_HTML_TIMEOUT,
    attempts: int = 3,
) -> tuple[bytes, str]:
    if src.startswith('data:'):
        return _decode_image_data_url(src)

    last_exc = None
    for attempt in range(1, attempts + 1):
        try:
            response = await fetch_async(
                src,
                timeout=timeout,
            )
            content_type = response.headers.get('Content-Type', '')
            if 'image/' not in content_type.lower():
                raise ValueError(
                    f'Unexpected image content type {content_type or "unknown"}'
                )
            return response.content, content_type
        except Exception as exc:
            last_exc = exc
            if attempt >= attempts:
                break
            await asyncio.sleep(min(0.5 * attempt, 1.5))

    assert last_exc is not None
    raise last_exc


async def _cache_arxiv_html_images(
    root,
    standard_id: str,
    timeout: Union[float, tuple] = ARXIV_HTML_TIMEOUT,
) -> int:
    async def cache_one(img) -> bool:
        src = img.get('src')
        if not src:
            return False

        try:
            data, content_type = await _load_arxiv_image_bytes(
                src,
                timeout=timeout,
            )
            ext = _guess_image_extension(content_type, src)
            upload_type = _image_content_type(content_type, ext)
            public_url = await upload_asset(
                standard_id,
                src,
                data,
                upload_type,
            )
            img['src'] = public_url
            return True
        except Exception as exc:
            # Keep the source document usable when an asset cannot be cached.
            img['src'] = src
            logger.warning(
                'arXiv HTML image cache failed src=%s error=%s',
                _summarize_arxiv_image_src(src),
                exc,
            )
            return False

    results = await asyncio.gather(
        *(cache_one(img) for img in root.find_all('img')),
    )
    return sum(1 for cached in results if cached)


def _build_local_arxiv_image_filename(
    src: str,
    ext: str,
    data: bytes,
) -> str:
    safe_ext = re.sub(r'[^A-Za-z0-9]+', '', ext).lower() or 'bin'
    if src.startswith('data:'):
        return f'{hashlib.sha256(data).hexdigest()[:16]}.{safe_ext}'

    basename = os.path.basename(urlsplit(src).path).strip()
    if len(basename) > 120:
        return f'{hashlib.sha256(data).hexdigest()[:16]}.{safe_ext}'
    if basename:
        stem, original_ext = os.path.splitext(basename)
        safe_stem = re.sub(r'[^A-Za-z0-9._-]+', '-', stem).strip('-._')
        if safe_stem:
            return f'{safe_stem}.{safe_ext}'
        if original_ext:
            return f'{hashlib.sha256(data).hexdigest()[:16]}.{safe_ext}'
    return f'{hashlib.sha256(data).hexdigest()[:16]}.{safe_ext}'


def _summarize_arxiv_image_src(src: str) -> str:
    if src.startswith('data:'):
        return f'data:{hashlib.sha256(src.encode("utf-8")).hexdigest()[:12]}'
    return src


async def _mirror_arxiv_html_images_locally(
    root,
    local_dir: Union[str, os.PathLike[str]],
    *,
    url_prefix: Optional[str] = None,
    timeout: Union[float, tuple] = ARXIV_HTML_TIMEOUT,
) -> int:
    os.makedirs(local_dir, exist_ok=True)

    async def mirror_one(img) -> bool:
        src = img.get('src')
        if not src:
            return False

        try:
            data, content_type = await _load_arxiv_image_bytes(
                src,
                timeout=timeout,
            )
            ext = _guess_image_extension(content_type, src)
            filename = _build_local_arxiv_image_filename(src, ext, data)
            output_path = os.path.join(local_dir, filename)
            if not os.path.exists(output_path):
                with open(output_path, 'wb') as fh:
                    fh.write(data)

            if url_prefix:
                img['src'] = f"{url_prefix.rstrip('/')}/{filename}"
            else:
                img['src'] = filename
            return True
        except Exception as exc:
            # Keep the original source URL in Markdown when mirroring fails.
            img['src'] = src
            logger.warning(
                'arXiv HTML local image mirror failed src=%s error=%s',
                _summarize_arxiv_image_src(src),
                exc,
            )
            return False

    results = await asyncio.gather(
        *(mirror_one(img) for img in root.find_all('img')),
    )
    return sum(1 for mirrored in results if mirrored)


async def pack_arxiv_html_markdown(
    html: str,
    source_url: str,
    *,
    document_id: Optional[str] = None,
    cache: bool = True,
    local_image_dir: Optional[Union[str, os.PathLike[str]]] = None,
    local_image_prefix: Optional[str] = None,
    timeout: Union[float, tuple] = ARXIV_HTML_TIMEOUT,
) -> tuple[str, Optional[str]]:
    """Clean arXiv HTML, upload embedded images, and cache Markdown."""
    standard_id = (
        document_id
        if document_id and document_id.split(':', 1)[0].lower() == 'arxiv'
        else None
    )
    if cache and not standard_id:
        raise ValueError('document_id must be an arxiv:<id> cache key.')

    async def process_images(root) -> None:
        if cache:
            assert standard_id is not None
            await _cache_arxiv_html_images(root, standard_id, timeout=timeout)
            return

        if local_image_dir:
            await _mirror_arxiv_html_images_locally(
                root,
                local_image_dir,
                url_prefix=local_image_prefix,
                timeout=timeout,
            )

    image_processor = process_images if (cache or local_image_dir) else None
    markdown = await parse_arxiv_html_to_markdown(
        html,
        source_url,
        image_processor=image_processor,
    )
    line_count = _count_nonempty_markdown_lines(markdown)
    if standard_id and line_count < ARXIV_HTML_MIN_MARKDOWN_LINES:
        raise ValueError(
            'arXiv HTML parser produced too little Markdown '
            f'({line_count} non-empty lines).'
        )

    if cache and standard_id:
        try:
            cached = await upload_markdown(standard_id, markdown)
            return markdown, cached.url
        except Exception as exc:
            logger.warning(
                'arXiv HTML markdown upload failed id=%s error=%s',
                standard_id,
                exc,
            )
            return markdown, None

    return markdown, None


async def html_and_pack_arxiv_markdown(
    paper_id: str,
    versions: Optional[Sequence[Union[int, str]]] = None,
    *,
    document_id: Optional[str] = None,
    cache: bool = True,
    local_image_dir: Optional[Union[str, os.PathLike[str]]] = None,
    local_image_prefix: Optional[str] = None,
    timeout: Union[float, tuple] = ARXIV_HTML_TIMEOUT,
) -> tuple[str, Optional[str]]:
    """Fetch official arXiv HTML and pack it like the PDF OCR path."""
    base_id, _ = _split_arxiv_version_suffix(paper_id)
    base_id = normalize_arxiv_paper_id(base_id)
    html, source_url = await download_arxiv_html(
        paper_id,
        versions=versions,
        timeout=timeout,
    )
    return await pack_arxiv_html_markdown(
        html,
        source_url,
        document_id=document_id or f'arxiv:{base_id}',
        cache=cache,
        local_image_dir=local_image_dir,
        local_image_prefix=local_image_prefix,
        timeout=timeout,
    )


async def download_arxiv_pdf(
    paper_id: str,
    versions: list[str],
    *,
    categories: Optional[Sequence[str]] = None,
) -> Optional[bytes]:
    version_candidates = list(reversed(normalize_versions(versions or ['v1'])))
    id_candidates = arxiv_pdf_id_candidates(paper_id, categories)
    tried = set()

    for candidate_id in id_candidates:
        for version in version_candidates:
            gcs_url = build_gcs_url(candidate_id, version)
            if gcs_url in tried:
                continue
            tried.add(gcs_url)
            try:
                print(f'arXiv MD => Downloading mirrored PDF: {gcs_url}')
                content = await download_resource(gcs_url)
                if isinstance(content, bytes):
                    return content
            except Exception as exc:
                print(f'⚠️ arXiv mirrored PDF download failed: {exc}')

    for candidate_id in id_candidates:
        arxiv_url = f'https://arxiv.org/pdf/{candidate_id}.pdf'
        if arxiv_url in tried:
            continue
        tried.add(arxiv_url)
        try:
            print(f'arXiv MD => Downloading official arXiv PDF: {arxiv_url}')
            content = await download_resource(
                arxiv_url,
                rate_limit_key=ARXIV_PDF_RATE_LIMIT_KEY,
                rate_limit_seconds=ARXIV_FETCH_MIN_INTERVAL_SECONDS,
            )
            if isinstance(content, bytes):
                return content
        except UpstreamBusyError:
            raise
        except Exception as exc:
            print(f'⚠️ arXiv official PDF download failed: {exc}')
    return None


async def get_arxiv_markdown_content(
    identifier: str, return_content: bool = False,
    refresh: bool = False, fast: bool = False
) -> tuple[Optional[str], Optional[str]]:
    meta = await get_arxiv_paper_info_by_id(identifier)
    if fast:
        return None, '\n\n'.join([
            f"{meta.get('title', 'No Title')}",
            f"Abstract\n{meta.get('abstract', 'No abstract available.').replace('\n', ' ')}",
            f"Introduction\n{meta.get('introduction', 'No introduction available.').replace('\n', ' ')}",
        ])
    if not meta:
        return None, None

    paper_id = ''
    for candidate in (meta.get('id'), identifier):
        if not candidate:
            continue
        try:
            source, id_type, id_value = parse_identifier(str(candidate))
            if source == 'arxiv' and id_type == 'id':
                paper_id = str(id_value)
                break
        except ValueError:
            continue
    if not paper_id:
        return None, None

    standard_id = normalize_standard_document_id('arxiv', paper_id)

    # Check document cache before contacting upstream renderers.
    if not refresh:
        try:
            cached = await cached_markdown(standard_id)
            if cached:
                print(f'arXiv MD => Found in document cache: {cached.url}')
                markdown = await download_cached_markdown(standard_id)
                if is_arxiv_latexml_error_markdown(markdown):
                    print(
                        '⚠️ arXiv MD => Ignoring cached LaTeXML error '
                        f'page for {paper_id}'
                    )
                elif _is_arxiv_markdown_too_short(markdown):
                    line_count = _count_nonempty_markdown_lines(markdown)
                    print(
                        '⚠️ arXiv MD => Ignoring short cached markdown '
                        f'for {paper_id}: {line_count} non-empty lines'
                    )
                elif return_content:
                    if markdown:
                        return None, markdown
                else:
                    return cached.url, None
        except Exception as e:
            print(f'⚠️ Error checking document cache: {e}')

    versions = meta.get('extended', {}).get('versions', [])
    try:
        print(f'arXiv MD => Fetching HTML for {paper_id}...')
        markdown, url = await html_and_pack_arxiv_markdown(
            paper_id,
            versions=versions,
            document_id=standard_id,
            cache=True,
        )
        if markdown:
            print('arXiv MD => HTML parser succeeded')
            if return_content or not url:
                return None, markdown
            return url, None
    except Exception as e:
        print(f'⚠️ arXiv HTML markdown failed: {e}')

    try:
        print(f'arXiv MD => Downloading PDF for {paper_id}...')
        pdf_bytes = await download_arxiv_pdf(
            paper_id,
            versions,
            categories=meta.get('categories') or [],
        )
        if pdf_bytes:
            print(f'arXiv MD => OCR processing PDF bytes for {paper_id}')
            ocr_data = await ocr(pdf_bytes, text_only=False)
            try:
                markdown, cached = await pack_ocr_markdown(
                    standard_id,
                    ocr_data,
                )
            except Exception as cache_exc:
                print(f'⚠️ arXiv OCR markdown upload failed: {cache_exc}')
                markdown = '\n\n'.join(
                    page.get('markdown', '')
                    for page in ocr_data.get('pages', [])
                )
                cached = None
            if markdown:
                if return_content or cached is None:
                    return None, markdown
                return cached.url, None
    except UpstreamBusyError:
        raise
    except Exception as e:
        detail = f'{type(e).__name__}: {e}'
        print(f'⚠️ arXiv PDF OCR markdown failed: {detail}')
        raise UpstreamBusyError(
            f'arXiv PDF OCR deferred for {paper_id}: {detail}'
        ) from e

    return None, None



__all__ = [
    'ARXIV_TABLE_NAME',
    'ARXIV_VECTOR_COLUMN',
    'ArxivOAIHarvester',
    'ArxivRSSWorker',
    'ArxivRecord',
    'DEFAULT_DATE_RANGE_END',
    'DEFAULT_DATE_RANGE_START',
    'HARVEST_START_DATE',
    'MAX_CITATION_COUNT',
    'MAX_DATE_RANGE',
    'MAX_RERANK_INPUT_LEN',
    'MAX_SUBQUERY_COUNT',
    'MIN_DATE_RANGE',
    'QueryConfigurationArxiv',
    'SCORING_YEAR_RANGE',
    'arxiv_pdf_id_candidates',
    'build_arxiv_rss_url',
    'build_gcs_url',
    'download_arxiv_pdf',
    'expand_markdown_placeholders',
    'get_arxiv_knowledge_cutoff_date',
    'get_arxiv_markdown_content',
    'get_arxiv_paper_info_by_id',
    'get_arxiv_source_meta_by_id',
    'html_and_pack_arxiv_markdown',
    'pack_arxiv_html_markdown',
    'parse_arxiv_category_taxonomy_archives',
    'parse_arxiv_rss_response',
    'query_arxiv',
]
