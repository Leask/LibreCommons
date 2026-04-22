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
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote, unquote_to_bytes, urlsplit
from xml.etree import ElementTree as ET

from pydantic import BaseModel, ConfigDict

from lib.db import (
    SUB_QUERY_COUNT,
    execute_query,
    normalize_keywords,
    query,
)
from lib.env import GlobalConfig
from lib.embedding import ocr, text_encode
from lib.llm import refine_query
from lib.reranker import (
    MAX_RERANK_INPUT_LEN,
    RERANK_FACTOR,
    get_rerank_input_limit,
    rerank,
)
from lib.gcs import build_arxiv_pdf_url as build_gcs_url
from lib.arxiv_html2md import (
    ARXIV_HTML_TIMEOUT,
    _split_arxiv_version_suffix,
    download_arxiv_html,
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
from lib.oai import BaseOAIHarvester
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
    pack_resp_for_agent,
    pack_max_score,
    parse_identifier,
    query_cache_async,
    unaccent,
    upsert_cache_async,
)
from lib.db import SCHEMA, index_name, table_name
from lib.sql import (
    hybrid_bm25_component_sql,
    hybrid_linear_recency_score_sql,
    hybrid_semantic_score_sql,
    hybrid_vector_component_sql,
    hybrid_weighted_fusion_sql,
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

OAI_NS = {'oai': 'http://www.openarchives.org/OAI/2.0/'}
ARXIV_NS = {'arxiv': 'http://arxiv.org/OAI/arXiv/'}
ARXIV_RAW_NS = {'raw': 'http://arxiv.org/OAI/arXivRaw/'}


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
        'doi': record.doi,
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
        supplements = await self.fetch_raw_supplements(task.harvest_date)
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
    ) -> Tuple[int, int]:
        if not records:
            return 0, 0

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
            return len(payloads), 0

        existing = await fetch_existing_ids(
            [str(payload['id']) for payload in payloads]
        )
        await self.upsert_metadata_payloads(payloads)
        inserted = sum(
            1 for payload in payloads
            if str(payload['id']).lower() not in existing
        )
        updated = len(payloads) - inserted
        return inserted, updated

    async def upsert_metadata_payloads(
        self,
        payloads: Sequence[dict],
    ) -> None:
        rows = [_json_payload(payload) for payload in payloads]
        if not rows:
            return
        await execute_query(
            f"""
            WITH raw AS (
                SELECT *
                FROM jsonb_to_recordset(%s::jsonb) AS item(
                    id text,
                    submitter text,
                    authors jsonb,
                    title text,
                    comments text,
                    journal_ref text,
                    doi text,
                    report_no text,
                    categories jsonb,
                    version integer,
                    license text,
                    abstract text,
                    publish_date integer
                )
            ),
            prepared AS (
                SELECT
                    NULLIF(btrim(id), '')::citext AS id,
                    COALESCE(NULLIF(btrim(submitter), ''), '') AS submitter,
                    COALESCE((
                        SELECT array_agg(btrim(value) ORDER BY ordinality)
                        FROM jsonb_array_elements_text(
                            COALESCE(authors, '[]'::jsonb)
                        ) WITH ORDINALITY AS author(value, ordinality)
                        WHERE btrim(value) <> ''
                    ), ARRAY[]::text[]) AS authors,
                    COALESCE(NULLIF(btrim(title), ''), '') AS title,
                    COALESCE(NULLIF(btrim(comments), ''), '') AS comments,
                    COALESCE(
                        NULLIF(btrim(journal_ref), ''),
                        ''
                    ) AS journal_ref,
                    COALESCE(NULLIF(btrim(doi), ''), '') AS doi,
                    COALESCE(NULLIF(btrim(report_no), ''), '') AS report_no,
                    COALESCE((
                        SELECT array_agg(btrim(value) ORDER BY ordinality)
                        FROM jsonb_array_elements_text(
                            COALESCE(categories, '[]'::jsonb)
                        ) WITH ORDINALITY AS category(value, ordinality)
                        WHERE btrim(value) <> ''
                    ), ARRAY[]::text[]) AS categories,
                    GREATEST(COALESCE(version, 1), 1)::smallint AS version,
                    COALESCE(NULLIF(btrim(license), ''), '') AS license,
                    COALESCE(NULLIF(btrim(abstract), ''), '') AS abstract,
                    publish_date
                FROM raw
            )
            INSERT INTO {ARXIV_TABLE_NAME} AS existing (
                id,
                submitter,
                authors,
                title,
                comments,
                journal_ref,
                doi,
                report_no,
                categories,
                version,
                license,
                abstract,
                publish_date,
                updated_at
            )
            SELECT
                id,
                submitter,
                authors,
                title,
                comments,
                journal_ref,
                doi,
                report_no,
                categories,
                version,
                license,
                abstract,
                publish_date,
                CURRENT_TIMESTAMP
            FROM prepared
            ON CONFLICT (id) DO UPDATE
            SET submitter = COALESCE(
                    NULLIF(EXCLUDED.submitter, ''),
                    existing.submitter
                ),
                authors = CASE
                    WHEN cardinality(EXCLUDED.authors) > 0
                    THEN EXCLUDED.authors
                    ELSE existing.authors
                END,
                title = COALESCE(NULLIF(EXCLUDED.title, ''), existing.title),
                comments = COALESCE(
                    NULLIF(EXCLUDED.comments, ''),
                    existing.comments
                ),
                journal_ref = COALESCE(
                    NULLIF(EXCLUDED.journal_ref, ''),
                    existing.journal_ref
                ),
                doi = COALESCE(NULLIF(EXCLUDED.doi, ''), existing.doi),
                report_no = COALESCE(
                    NULLIF(EXCLUDED.report_no, ''),
                    existing.report_no
                ),
                categories = CASE
                    WHEN cardinality(EXCLUDED.categories) > 0
                    THEN EXCLUDED.categories
                    ELSE existing.categories
                END,
                version = CASE
                    WHEN EXCLUDED.version > existing.version
                    THEN EXCLUDED.version
                    ELSE existing.version
                END,
                license = COALESCE(
                    NULLIF(EXCLUDED.license, ''),
                    existing.license
                ),
                abstract = COALESCE(
                    NULLIF(EXCLUDED.abstract, ''),
                    existing.abstract
                ),
                publish_date = COALESCE(
                    EXCLUDED.publish_date,
                    existing.publish_date
                ),
                updated_at = CURRENT_TIMESTAMP
            """.strip(),
            (json.dumps(rows, ensure_ascii=False),),
        )

    def serialize_record(self, record: ArxivRecord) -> dict:
        return record_to_dict(record)

    def log_task_complete(self, stats: dict) -> None:
        log_fn = logger.debug if GlobalConfig.DRYRUN else logger.info
        log_fn(
            'Harvest complete date=%s fetched=%s inserted=%s skipped=%s iterations=%s',
            stats.get('harvest_date'),
            stats.get('fetched'),
            stats.get('inserted'),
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
    str_sql = []
    values = []
    categories = assert_categories(categories)
    organizations = assert_organizations(organizations)
    if date_range_start != MIN_DATE_RANGE or date_range_end != MAX_DATE_RANGE:
        str_sql.append(f"""arxiv.publish_date BETWEEN %s AND %s""")
        values.extend([date_range_start, date_range_end])
    if categories:
        str_sql.append('cardinality(arxiv.categories) > 0')
        str_sql.append('arxiv.categories && %s::text[]')
        values.append(categories)
    if organizations:
        str_sql.append(f"""({" OR ".join([
            f"arxiv.organizations ILIKE %s" for _ in organizations
        ])})""")
        values.extend([f'%{o}%' for o in organizations if o])
    return ' AND '.join(str_sql), values


def _build_hybrid_query_text(keywords: Sequence[str]) -> str:
    return ' '.join(normalize_keywords(keywords))


def _build_publish_date_sql(publish_date_expr: str) -> str:
    padded = f"LPAD({publish_date_expr}::text, 8, '0')"
    parsed = f"TO_DATE({padded}, 'YYYYMMDD')"
    return f"""CASE
        WHEN {publish_date_expr} IS NULL OR {publish_date_expr} <= 0
            THEN NULL::date
        WHEN TO_CHAR({parsed}, 'YYYYMMDD') = {padded}
            THEN {parsed}
        ELSE NULL::date
    END"""


def _build_recency_score_sql(publish_date_expr: str) -> str:
    published_on_sql = _build_publish_date_sql(publish_date_expr)
    return hybrid_linear_recency_score_sql(
        published_on_sql,
        window_days=ARXIV_RECENCY_WINDOW_DAYS,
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
    filter_sql, filter_values = template_filter(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end
    )
    filter_sql = f'WHERE {filter_sql}' if filter_sql else ''
    query_text = _build_hybrid_query_text(keywords)
    has_vector = bool(vector)
    has_bm25 = bool(query_text)
    limit = max(int(final_k or 0), 1)
    if has_vector and has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS vector_candidate_k,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        vector_candidates AS (
            SELECT
                arxiv.id,
                (arxiv.{ARXIV_VECTOR_COLUMN} <-> %s::vector::halfvec)::real
                    AS vector_distance
            FROM {table_name} AS arxiv
            WHERE arxiv.{ARXIV_VECTOR_COLUMN} IS NOT NULL
            ORDER BY arxiv.{ARXIV_VECTOR_COLUMN} <-> %s::vector::halfvec
            LIMIT (SELECT vector_candidate_k FROM params)
        ),
        bm25_candidates AS (
            SELECT
                arxiv.id,
                h.score AS title_abstract_bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{ARXIV_TITLE_ABSTRACT_BM25_INDEX_NAME}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {table_name} AS arxiv ON arxiv.ctid = h.ctid
        ),
        candidate_pool AS (
            SELECT id FROM vector_candidates
            UNION
            SELECT id FROM bm25_candidates
        ),
        filtered_docs AS (
            SELECT arxiv.id, arxiv.publish_date
            FROM candidate_pool AS pool
            JOIN {table_name} AS arxiv ON arxiv.id = pool.id
            {filter_sql}
        ),
        pool_max AS (
            SELECT COALESCE(
                MAX(b.title_abstract_bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs AS docs
            LEFT JOIN bm25_candidates AS b ON b.id = docs.id
        ),
        scored AS (
            SELECT
                docs.id,
                docs.publish_date,
                v.vector_distance,
                COALESCE(b.title_abstract_bm25_score, 0.0::real)
                    AS title_abstract_bm25_score,
                GREATEST(
                    0.0::double precision,
                    1.0::double precision
                        - (
                            (
                                v.vector_distance::double precision
                                * v.vector_distance::double precision
                            ) / 2.0::double precision
                        )
                ) AS vector_sim,
                CASE
                    WHEN max_scores.max_bm25_score > 0.0::real
                        THEN COALESCE(
                            b.title_abstract_bm25_score,
                            0.0::real
                        ) / max_scores.max_bm25_score
                    ELSE 0.0::real
                END AS bm25_norm
            FROM filtered_docs AS docs
            LEFT JOIN vector_candidates AS v ON v.id = docs.id
            LEFT JOIN bm25_candidates AS b ON b.id = docs.id
            CROSS JOIN pool_max AS max_scores
        )
        SELECT
            scored.id,
            scored.vector_distance,
            scored.title_abstract_bm25_score,
            scored.vector_sim,
            scored.bm25_norm,
            (
                {hybrid_weighted_fusion_sql(
                    hybrid_semantic_score_sql(
                        ARXIV_HYBRID_VECTOR_COMPONENT_SQL,
                        ARXIV_HYBRID_BM25_COMPONENT_SQL,
                        semantic_score_max=HYBRID_SEMANTIC_SCORE_MAX,
                    ),
                    _build_recency_score_sql('scored.publish_date'),
                    semantic_weight=ARXIV_SEMANTIC_WEIGHT,
                    recency_weight=ARXIV_RECENCY_WEIGHT,
                )}
            ) AS fusion_score
        FROM scored
        ORDER BY fusion_score DESC, scored.id
        LIMIT (SELECT final_k FROM params)"""
        values = (
            query_text,
            ARXIV_HYBRID_BM25_FIELDS,
            ARXIV_HYBRID_BM25_FIELD_WEIGHTS,
            ARXIV_HYBRID_VECTOR_CANDIDATE_K,
            ARXIV_HYBRID_BM25_CANDIDATE_K,
            limit,
            vector,
            vector,
            *filter_values,
        )
        return sql, values
    if has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        bm25_candidates AS (
            SELECT
                arxiv.id,
                h.score AS title_abstract_bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{ARXIV_TITLE_ABSTRACT_BM25_INDEX_NAME}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {table_name} AS arxiv ON arxiv.ctid = h.ctid
        ),
        filtered_docs AS (
            SELECT
                arxiv.id,
                arxiv.publish_date,
                candidates.title_abstract_bm25_score
            FROM bm25_candidates AS candidates
            JOIN {table_name} AS arxiv ON arxiv.id = candidates.id
            {filter_sql}
        ),
        pool_max AS (
            SELECT COALESCE(
                MAX(title_abstract_bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs
        )
        SELECT
            docs.id,
            NULL::real AS vector_distance,
            docs.title_abstract_bm25_score,
            0.0::double precision AS vector_sim,
            CASE
                WHEN max_scores.max_bm25_score > 0.0::real
                    THEN docs.title_abstract_bm25_score
                        / max_scores.max_bm25_score
                ELSE 0.0::real
            END AS bm25_norm,
            (
                {hybrid_weighted_fusion_sql(
                    hybrid_semantic_score_sql(
                        '0.0::double precision',
                        'CASE\n'
                        '                    WHEN max_scores.max_bm25_score > 0.0::real\n'
                        '                        THEN docs.title_abstract_bm25_score\n'
                        '                            / max_scores.max_bm25_score\n'
                        '                    ELSE 0.0::real\n'
                        '                END',
                        semantic_score_max=HYBRID_SEMANTIC_SCORE_MAX,
                    ),
                    _build_recency_score_sql('docs.publish_date'),
                    semantic_weight=ARXIV_SEMANTIC_WEIGHT,
                    recency_weight=ARXIV_RECENCY_WEIGHT,
                )}
            ) AS fusion_score
        FROM filtered_docs AS docs
        CROSS JOIN pool_max AS max_scores
        ORDER BY fusion_score DESC, docs.id
        LIMIT (SELECT final_k FROM params)"""
        values = (
            query_text,
            ARXIV_HYBRID_BM25_FIELDS,
            ARXIV_HYBRID_BM25_FIELD_WEIGHTS,
            ARXIV_HYBRID_BM25_CANDIDATE_K,
            limit,
            *filter_values,
        )
        return sql, values
    if has_vector:
        sql = f"""WITH params AS (
            SELECT
                %s::int4 AS vector_candidate_k,
                %s::int4 AS final_k
        ),
        vector_candidates AS (
            SELECT
                arxiv.id,
                (arxiv.{ARXIV_VECTOR_COLUMN} <-> %s::vector::halfvec)::real
                    AS vector_distance
            FROM {table_name} AS arxiv
            WHERE arxiv.{ARXIV_VECTOR_COLUMN} IS NOT NULL
            ORDER BY arxiv.{ARXIV_VECTOR_COLUMN} <-> %s::vector::halfvec
            LIMIT (SELECT vector_candidate_k FROM params)
        ),
        filtered_docs AS (
            SELECT
                arxiv.id,
                arxiv.publish_date,
                candidates.vector_distance
            FROM vector_candidates AS candidates
            JOIN {table_name} AS arxiv ON arxiv.id = candidates.id
            {filter_sql}
        )
        SELECT
            docs.id,
            docs.vector_distance,
            0.0::real AS title_abstract_bm25_score,
            {ARXIV_VECTOR_ONLY_SIM_SQL} AS vector_sim,
            0.0::real AS bm25_norm,
            (
                {hybrid_weighted_fusion_sql(
                    hybrid_semantic_score_sql(
                        ARXIV_VECTOR_ONLY_COMPONENT_SQL,
                        '0.0::double precision',
                        semantic_score_max=HYBRID_SEMANTIC_SCORE_MAX,
                    ),
                    _build_recency_score_sql('docs.publish_date'),
                    semantic_weight=ARXIV_SEMANTIC_WEIGHT,
                    recency_weight=ARXIV_RECENCY_WEIGHT,
                )}
            ) AS fusion_score
        FROM filtered_docs AS docs
        ORDER BY fusion_score DESC, docs.id
        LIMIT (SELECT final_k FROM params)"""
        values = (
            ARXIV_HYBRID_VECTOR_CANDIDATE_K,
            limit,
            vector,
            vector,
            *filter_values,
        )
        return sql, values
    sql = f"""SELECT
        arxiv.id,
        NULL::real AS vector_distance,
        0.0::real AS title_abstract_bm25_score,
        0.0::double precision AS vector_sim,
        0.0::real AS bm25_norm,
        0.0::double precision AS fusion_score
        FROM {table_name} AS arxiv
        {filter_sql}
        ORDER BY arxiv.publish_date DESC NULLS LAST,
            arxiv.citation_count DESC NULLS LAST,
            arxiv.id DESC
        LIMIT %s"""
    values = (*filter_values, limit)
    return sql, values


def template_fetch_arxiv_paper_info(ids: list, id_type) -> tuple:
    if id_type not in ('id', 'doi'):
        raise ValueError(f'Unsupported arXiv identifier type: {id_type}')
    if id_type == 'doi':
        where_clause = 'arxiv.doi = ANY(%s::text[])'
        values = ([str(id) for id in ids],)
    else:
        where_clause = 'arxiv.id = ANY(%s::citext[])'
        values = ([str(id) for id in ids],)
    sql = f"""SELECT arxiv.id, arxiv.submitter,
        arxiv.authors, arxiv.title, arxiv.comments,
        arxiv.journal_ref, arxiv.doi, arxiv.report_no,
        arxiv.version, arxiv.license,
        arxiv.abstract, arxiv.categories, arxiv.citation_count,
        COALESCE(arxiv.publish_date, 0) AS publish_date,
        COALESCE(arxiv.introduction, '') as introduction,
        arxiv.orgs_ror, arxiv.orgs_nk
        FROM {ARXIV_TABLE_NAME} AS arxiv
        WHERE {where_clause}
        """
    return sql, values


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


def format_arxiv_pub_date(publish_date: Optional[int]) -> str:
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
    id = f'arxiv:{paper_id}' if paper_id else ''
    url_source = f"https://arxiv.org/abs/{paper_id}" if paper_id else ''
    url_pdf = meta.get('url_pdf') or meta.get('pdf_url') or (
        build_arxiv_pdf_url(paper_id) if paper_id else ''
    )
    base_url = get_public_base_url()
    url_identifier = f'arxiv:{quote(paper_id, safe="")}' if paper_id else ''
    url_ii = f"{base_url}/documents/{url_identifier}" if id else ''
    url_markdown = f"{base_url}/api/markdown/plain/{url_identifier}" if id else ''
    return {
        'id': id,
        'doi': meta.get('doi') or '',
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': meta.get('organizations') or [],
        'categories': meta.get('categories') or [],
        'pub_date': format_arxiv_pub_date(meta.get('publish_date')),
        'journal': meta.get('journal_ref') or '',
        'license': meta.get('license') or '',
        'reference_count': meta.get('citation_count') or 0,
        'url_ii': url_ii,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'extended': {
            'id': paper_id,
            'submitter': normalize_submitter(meta.get('submitter')),
            'report_no': meta.get('report_no') or '',
            'versions': normalize_versions(
                meta.get('version') or meta.get('versions') or 1
            ),
            'url_pdf': url_pdf,
            'comments': meta.get('comments') or '',
        },
    }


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
        doi = get_text('arxiv:doi')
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
        unified_id = f"arxiv:{paper_id}"
        url_identifier = f'arxiv:{quote(paper_id, safe="")}'

        packed_meta['id'] = unified_id
        packed_meta['url_ii'] = f"{base_url}/documents/{url_identifier}"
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
        if item_text.startswith('arxiv:'):
            _, parsed_id_type, parsed_id = parse_identifier(item_text)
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
    refine_query: bool = True
    rerank: bool = True
    categories: Optional[list[str]] = None
    organizations: Optional[list[str]] = None
    date_range_start: int = MIN_DATE_RANGE
    date_range_end: int = MAX_DATE_RANGE
    refresh: bool = False
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "refine_query": True,
                "rerank": True,
                "categories": ["cs.AI", "cs.LG"],
                "organizations": ["NVIDIA", "Google"],
                "date_range_start": 198905,
                "date_range_end": 198907,
                "refresh": False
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


def _normalize_tool_categories(
    categories: Optional[list[str]] = None,
) -> Optional[list[str]]:
    normalized = [
        category
        for category in assert_categories(categories)
        if '.' in category
    ]
    return normalized or None


async def query_arxiv(
    topic,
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
        config.rerank = False
        max_results = int(max_results * RERANK_FACTOR)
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
        'query': topic,
        'config': config.model_dump(),
    }
    del query_cache_key['config']['refresh']
    if config.refresh:
        print(f'🔍 Skipping query cache: {query_cache_key}')
    else:
        cached_result = await query_cache_async(query_cache_key, pack_arxiv_meta)
        if cached_result:
            return cached_result

    tp_resp = None
    if isinstance(topic, dict) and ('sentences' in topic or 'keywords' in topic):
        tp_resp = {
            'sentences': topic['sentences'] if 'sentences' in topic else [],
            'keywords': topic['keywords'] if 'keywords' in topic else [],
        }
    if not isinstance(topic, str):
        topic = json.dumps(topic).replace('"', ' ').replace(
            '{', ' ').replace('}', ' ').strip()
    if not tp_resp:
        tp_resp = {'sentences': [topic], 'keywords': [topic]}
        if config.refine_query:
            print('> Refining query...')
            try:
                refined_resp = await refine_query(topic)
                assert isinstance(refined_resp, dict)
                assert 'sentences' in refined_resp and 'keywords' in refined_resp
                tp_resp = refined_resp
            except Exception as exc:
                print(f'Error refining query: {exc}')
                print('Failed to refine query, using original topic.')

    tp_resp['sentences'] = tp_resp['sentences'][:MAX_SUBQUERY_COUNT]
    tp_resp['keywords'] = tp_resp['keywords'][:MAX_SUBQUERY_COUNT]
    print('Parsed query: ', tp_resp)
    tp_resp['vector'] = (
        await text_encode(', '.join(tp_resp['sentences']), query=True)
        if tp_resp['sentences'] else None
    )
    rerank_input_limit = get_rerank_input_limit(max_results)
    sql, values = template_hybrid_search_arxiv(
        ARXIV_TABLE_NAME,
        tp_resp['vector'],
        tp_resp['keywords'] or [],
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
    if m_res_intermediate:
        print('> Enrich results...')
        papers_res = await get_arxiv_paper_info_by_id(
            [row['id'] for row in m_res_intermediate],
            raw=True,
        )
        papers_map = {row['id']: row for row in papers_res}
        enriched_rows = []
        for row in m_res_intermediate:
            paper = papers_map.get(row['id'])
            if not paper:
                continue
            enriched_rows.append({**paper, **row})
        m_res_intermediate = enriched_rows

    rerank_success = False
    if config.rerank and len(m_res_intermediate) > 1:
        print('> Reranking...')
        print('> Input size: ', len(m_res_intermediate))
        try:
            scores = await rerank(topic, ['\n'.join([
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
            bm25_score = pack_max_score((row.get('title_abstract_bm25_score'),))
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
    return pack_resp_for_agent(m_res_final, pack_arxiv_meta)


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
                rate_limit_key='arxiv_html',
                rate_limit_seconds=ARXIV_FETCH_MIN_INTERVAL_SECONDS,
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
    image_count = 0
    for img in root.find_all('img'):
        src = img.get('src')
        if not src:
            continue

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
            image_count += 1
        except Exception as exc:
            logger.warning(
                'arXiv HTML image cache failed src=%s error=%s',
                _summarize_arxiv_image_src(src),
                exc,
            )

    return image_count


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
    image_count = 0
    os.makedirs(local_dir, exist_ok=True)

    for img in root.find_all('img'):
        src = img.get('src')
        if not src:
            continue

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
            image_count += 1
        except Exception as exc:
            logger.warning(
                'arXiv HTML local image mirror failed src=%s error=%s',
                _summarize_arxiv_image_src(src),
                exc,
            )

    return image_count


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
        if document_id and document_id.startswith('arxiv:')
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


async def download_arxiv_pdf(paper_id: str, versions: list[str]) -> Optional[bytes]:
    base_id, _ = _split_arxiv_version_suffix(paper_id)
    base_id = normalize_arxiv_paper_id(base_id)
    version_candidates = list(reversed(normalize_versions(versions or ['v1'])))
    tried = set()

    for version in version_candidates:
        gcs_url = build_gcs_url(base_id, version)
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

    arxiv_url = f'https://arxiv.org/pdf/{base_id}.pdf'
    print(f'arXiv MD => Downloading official arXiv PDF: {arxiv_url}')
    content = await download_resource(
        arxiv_url,
        rate_limit_key=ARXIV_PDF_RATE_LIMIT_KEY,
        rate_limit_seconds=ARXIV_FETCH_MIN_INTERVAL_SECONDS,
    )
    return content if isinstance(content, bytes) else None


async def get_arxiv_markdown_content(
    identifier: str, force_fetch: bool = False,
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

    paper_id = meta.get('extended', {}).get('id', '')
    if not paper_id:
        try:
            _, id_type, id_value = parse_identifier(identifier)
            if id_type == 'id':
                paper_id = str(id_value)
        except ValueError:
            paper_id = ''
    if not paper_id:
        return None, None

    standard_id = normalize_standard_document_id('arxiv', paper_id)

    # Check document cache before contacting upstream renderers.
    if not refresh:
        try:
            cached = await cached_markdown(standard_id)
            if cached:
                print(f'arXiv MD => Found in document cache: {cached.url}')
                if force_fetch:
                    markdown = await download_cached_markdown(standard_id)
                    if markdown:
                        return None, markdown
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
            if force_fetch or not url:
                return None, markdown
            return url, None
    except Exception as e:
        print(f'⚠️ arXiv HTML markdown failed: {e}')

    try:
        print(f'arXiv MD => Downloading PDF for {paper_id}...')
        pdf_bytes = await download_arxiv_pdf(paper_id, versions)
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
                if force_fetch or cached is None:
                    return None, markdown
                return cached.url, None
    except Exception as e:
        print(f'⚠️ arXiv PDF OCR markdown failed: {e}')

    return None, None


async def query_arxiv_tool(
    query: str,
    max_results: int,
    categories: list[str] | None = None,
    organizations: list[str] | None = None,
    date_range_start: int | None = None,
    date_range_end: int | None = None,
):
    """
Search arXiv papers using a natural-language query.

Args:
    query: The user intent or search request as plain text.
    max_results: Maximum number of documents to return.
    categories: Optional arXiv category filters such as `cs.AI`.
    organizations: Optional organization filters such as `NVIDIA`.
    date_range_start: Optional start date filter in YYYY, YYYYMM, or
        YYYYMMDD form.
    date_range_end: Optional end date filter in YYYY, YYYYMM, or
        YYYYMMDD form.
    """
    config_kwargs = {
        'refine_query': True,
        'categories': _normalize_tool_categories(categories),
        'organizations': organizations,
    }
    if date_range_start is not None:
        config_kwargs['date_range_start'] = date_range_start
    if date_range_end is not None:
        config_kwargs['date_range_end'] = date_range_end
    config = QueryConfigurationArxiv(**config_kwargs)
    try:
        return await query_arxiv(
            query,
            max_results=max_results,
            config=config,
            agent_request=True,
        )
    except Exception as e:
        import traceback
        print(f"⚠️  Error querying arXiv: {e}")
        print(f"Error type: {type(e).__name__}")
        print(f"Traceback: {traceback.format_exc()}")
        return []



__all__ = [
    'ARXIV_TABLE_NAME',
    'ARXIV_VECTOR_COLUMN',
    'ArxivOAIHarvester',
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
    'build_gcs_url',
    'download_arxiv_pdf',
    'expand_markdown_placeholders',
    'get_arxiv_knowledge_cutoff_date',
    'get_arxiv_markdown_content',
    'get_arxiv_paper_info_by_id',
    'get_arxiv_source_meta_by_id',
    'html_and_pack_arxiv_markdown',
    'pack_arxiv_html_markdown',
    'query_arxiv',
    'query_arxiv_tool',
]
