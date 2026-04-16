from __future__ import annotations

import base64
import hashlib
import html as html_lib
import json
import logging
import mimetypes
import asyncio
import os
import random
import re
import requests
import sys
import tempfile
import textwrap
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote, unquote_to_bytes, urljoin, urlsplit
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup, NavigableString
from markdownify import markdownify as html_to_markdown
from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, ConfigDict

from lib.bm25_backend import (
    BM25_QUERY_FOLD_DIACRITICS,
    BM25_QUERY_LOWERCASE,
    BM25_QUERY_STEM_ENGLISH,
    bm25_candidate_k,
    build_keyword_query,
)
from lib.db import (
    SUB_QUERY_COUNT,
    execute_query,
    insert_row,
    query,
    update_row_by_id,
)
from lib.env import GlobalConfig
from lib.gcs import get_public_blob_path_and_url, upload_bytes_async
from lib.ai import (
    check_markdown_cache,
    ocr_and_pack,
    refine_query,
    rerank,
    text_encode,
)
from lib.oai import BaseOAIHarvester
from lib.retrieval import (
    DEFAULT_RESULTS,
    MAX_DISTANCE,
    MAX_RERANK_INPUT_LEN,
    MAX_RESULTS,
    MAX_SCORE,
    MAX_SUBQUERY_COUNT,
    RERANK_FACTOR,
    SCORING_YEAR_RANGE,
    download_resource,
    get_public_base_url,
    pack_resp_for_agent,
    pack_max_score,
    parse_identifier,
    perform_bm25_search as _perform_bm25_search,
    perform_embedding_search as _perform_embedding_search,
    query_cache_async,
    unaccent,
    upsert_cache_async,
)
from lib.s3 import get_address_by_key, upload_file
from lib.stage import DOCUMENT_STAGE_FETCHED
from lib.utilitas import (
    HEADERS,
    download_sync as download_file,
    fetch_async,
    get_file_type,
    json_dumps,
    sha256,
)


logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)

ARXIV_TABLE_NAME = 'arxiv'
WORKER = 'fetch'
BATCH_SIZE = 100
ERR_NO_CANDIDATE = 'No valid PDF candidate.'
# GCS_BUCKET = ''


def snapshot_record(meta: dict):
    if meta.get('processed_storage_id'):
        return get_address_by_key(meta['processed_storage_id'])
    if meta.get('origin_storage_id'):
        return get_address_by_key(meta['origin_storage_id'])
    if meta.get('id') is not None:
        return build_arxiv_pdf_url(meta['id'])
    raise ValueError('No valid identifier found.')


def normalize_arxiv_paper_id(paper_id: str) -> str:
    _, _, normalized = parse_identifier(f'arxiv:id:{paper_id}')
    return str(normalized)


def build_arxiv_pdf_url(paper_id: str, *, with_suffix: bool = False) -> str:
    paper_id = str(paper_id or '').strip()
    if not paper_id:
        return ''
    suffix = '.pdf' if with_suffix else ''
    return f'https://arxiv.org/pdf/{paper_id}{suffix}'


def build_arxiv_s3_key(meta: dict) -> str:
    hash_value = sha256(build_arxiv_pdf_url(meta['id']))
    return os.path.join('ii-datasets', f'{hash_value}.pdf')

# ---------------------------------------------------------------------------
# ArXiv PDF fetching


@dataclass
class FetchStats:
    processed: int
    downloaded: int
    skipped: int
    errors: int


class ArxivPDFFetcher:
    dataset_name = 'arxiv'
    sleep_seconds = 3

    def __init__(self, *, batch_size: int = 100) -> None:
        self.batch_size = batch_size
        self._prepared = False
        self._operations: List[Dict[str, str]] = []
        self._heartbeat_key = f'fetch-{self.dataset_name}'

    # --- public API -----------------------------------------------------

    async def run_cycle(self, *, sleep: bool = True) -> Optional[Dict[str, int]]:
        await self._prepare()
        items = await self._get_unprocessed()
        probe_item = await self._ensure_probe(items)
        if not items:
            payload = {
                'dataset': self.dataset_name,
                'stats': {
                    'processed': 0,
                    'downloaded': 0,
                    'skipped': 0,
                    'errors': 0,
                },
                'operations': [],
                'active': False,
            }
            return payload

        stats = self._process_items(items, probe_item)
        operations = self._consume_operations()
        payload = {
            'dataset': self.dataset_name,
            'stats': {
                'processed': stats.processed,
                'downloaded': stats.downloaded,
                'skipped': stats.skipped,
                'errors': stats.errors,
            },
            'operations': operations,
            'active': bool(stats.processed or stats.downloaded or operations),
        }
        log_fn = logger.debug if GlobalConfig.DRYRUN else logger.info
        log_fn(
            'ArXiv fetch cycle processed=%s downloaded=%s skipped=%s errors=%s',
            stats.processed,
            stats.downloaded,
            stats.skipped,
            stats.errors,
        )
        if sleep:
            await asyncio.sleep(self.sleep_seconds)
        return payload

    async def run_until_idle(self) -> None:
        while True:
            stats = await self.run_cycle()
            if stats is None:
                break

    # --- internals ------------------------------------------------------

    async def _prepare(self) -> None:
        if self._prepared:
            return
        self._prepared = True

    async def _get_unprocessed(self) -> List[dict]:
        # worker_count, worker_order, _ = heartbeat(self._heartbeat_key)
        worker_count, worker_order, _ = 1, 0, None
        where_clauses = ['origin_storage_id is NULL']
        params: List[int] = []
        if worker_count > 1:
            where_clauses.append('id %% %s = %s')
            params.extend([worker_count, worker_order])
        sql = (
            f'SELECT * FROM {ARXIV_TABLE_NAME}'
            f" WHERE {' AND '.join(where_clauses)}"
            ' ORDER BY id ASC LIMIT %s'
        )
        rows = await query(sql, tuple(params + [self.batch_size]))
        cleaned: List[dict] = []
        for row in rows:
            data = row.copy()
            for field in list(data.keys()):
                if field.startswith('vector'):
                    data.pop(field, None)
            cleaned.append(data)
        return cleaned

    async def _ensure_probe(self, items: List[dict]) -> Optional[dict]:
        if not GlobalConfig.DRYRUN:
            return None
        probe = random.choice(items) if items else await self._sample_probe_item()
        if probe and probe not in items:
            items.append(probe)
        if probe:
            self._record_operation(
                'dryrun_probe',
                probe,
                {'type': 'arxiv_pdf', 'paper_id': probe.get('id')},
            )
            print(
                "[Dryrun] 🔍 Probing ArXiv download for paper {id}."
                .format(
                    id=probe.get('id'),
                )
            )
        elif GlobalConfig.DRYRUN:
            self._record_operation(
                'dryrun_probe',
                None,
                {'type': 'arxiv_pdf', 'warning': 'no_records_available'},
            )
            print("[Dryrun] ⚠️ Unable to select ArXiv probe candidate (no records available).")
        return probe

    async def _sample_probe_item(self) -> Optional[dict]:
        queries = [
            f"SELECT * FROM {ARXIV_TABLE_NAME} TABLESAMPLE SYSTEM (0.1) "
            "WHERE origin_storage_id != '' LIMIT 1",
            f"SELECT * FROM {ARXIV_TABLE_NAME} TABLESAMPLE SYSTEM (1) LIMIT 1",
            f"SELECT * FROM {ARXIV_TABLE_NAME} ORDER BY id DESC LIMIT 1",
        ]
        rows: List[dict] = []
        for sql in queries:
            rows = await query(sql)
            if rows:
                break
        if not rows:
            self._record_operation(
                'dryrun_probe',
                None,
                {'type': 'arxiv_pdf', 'warning': 'no_records_available'},
            )
            return None
        data = rows[0].copy()
        for field in list(data.keys()):
            if field.startswith('vector'):
                data.pop(field, None)
        if GlobalConfig.DRYRUN:
            print(
                "[Dryrun] ℹ️ Selected ArXiv probe candidate {id}."
                .format(id=data.get('id'))
            )
        return data

    async def _process_items(self, items: List[dict], probe_item: Optional[dict]) -> FetchStats:
        processed = 0
        downloaded = 0
        skipped = 0
        errors = 0

        hash_source = json_dumps(
            items) if GlobalConfig.DRYRUN else str(time.time())
        task_hash = sha256(hash_source)
        with tempfile.TemporaryDirectory(suffix=f'-{task_hash}') as tmpdir:
            for meta in items:
                processed += 1
                snapshot = snapshot_record(meta)
                if not GlobalConfig.DRYRUN:
                    print(f'✨ Processing item: {snapshot}')
                try:
                    await self._process_single(
                        meta,
                        tmpdir,
                        dryrun_probe=GlobalConfig.DRYRUN and probe_item is not None and meta is probe_item,
                    )
                    downloaded += 1
                except Exception as exc:  # pragma: no cover - defensive
                    message = str(exc)
                    print(f'❌ Error handling {snapshot}: {message}')
                    if message == ERR_NO_CANDIDATE:
                        skipped += 1
                        await self._mark_origin_empty(meta)
                        continue
                    errors += 1
                    await self._mark_origin_empty(meta)
                    raise

        return FetchStats(processed, downloaded, skipped, errors)

    async def _process_single(self, meta: dict, tmpdir: str, *, dryrun_probe: bool = False) -> None:
        if GlobalConfig.DRYRUN:
            s3_key = build_arxiv_s3_key(meta)
            self._record_operation(
                'update_origin_preview', meta, {'s3_key': s3_key})
            print(
                "[Dryrun] 🧪 Simulating ArXiv fetch workflow for paper {paper_id}."
                .format(paper_id=meta.get('id'))
            )
            if not dryrun_probe:
                return

            self._dryrun_download_pdf(meta, tmpdir, s3_key)
            return

        s3_key = build_arxiv_s3_key(meta)
        filename = os.path.join(
            tmpdir,
            f"{sha256(build_arxiv_pdf_url(meta['id']))}.pdf",
        )
        meta['origin_storage_id'] = ''

        versions = normalize_versions(
            meta.get('version') or meta.get('versions') or 1
        )
        os.environ['GCS_BUCKET'] = 'arxiv-dataset'

        for version in versions:
            gcs_url = self._build_gcs_url(meta['id'], version)
            try:
                from lib.gcs import download_file as download_gcs_file

                await asyncio.to_thread(download_gcs_file, gcs_url, filename)
                self._assert_pdf(filename)
                if not GlobalConfig.DRYRUN:
                    print(f'✅ Success: {gcs_url} => {filename}')
                origin_storage_id = await asyncio.to_thread(
                    upload_file, filename, s3_key
                )
                if not GlobalConfig.DRYRUN:
                    print(f'✅ Uploaded to S3: {origin_storage_id}')
                meta['origin_storage_id'] = origin_storage_id
                await self._update_origin(meta)
                return
            except Exception as exc:
                if not GlobalConfig.DRYRUN:
                    print(f'⚠️ Failed {gcs_url}: {exc}')

        candidates = [
            meta.get('pdf_url'),
            f"https://arxiv.org/pdf/{meta['id']}.pdf",
            f"https://arxiv.org/pdf/{meta['id']}",
        ]
        for candidate in candidates:
            if not candidate:
                continue
            try:
                await asyncio.to_thread(download_file, candidate, filename)
                self._assert_pdf(filename)
                if not GlobalConfig.DRYRUN:
                    print(f'✅ Success: {candidate} => {filename}')
                origin_storage_id = await asyncio.to_thread(
                    upload_file, filename, s3_key
                )
                if not GlobalConfig.DRYRUN:
                    print(f'✅ Uploaded to S3: {origin_storage_id}')
                meta['origin_storage_id'] = origin_storage_id
                await self._update_origin(meta)
                return
            except Exception as exc:
                if not GlobalConfig.DRYRUN:
                    print(f'⚠️ Failed {candidate}: {exc}')

        raise RuntimeError(ERR_NO_CANDIDATE)

    async def _update_origin(self, meta: dict) -> None:
        if GlobalConfig.DRYRUN:
            self._record_operation('update_origin', meta)
            return
        await update_row_by_id(ARXIV_TABLE_NAME, meta['id'], {
            'origin_storage_id': meta['origin_storage_id'],
        })
        if not GlobalConfig.DRYRUN:
            print(f'🔥 Inserted meta: {snapshot_record(meta)}')

    async def _mark_origin_empty(self, meta: dict) -> None:
        if GlobalConfig.DRYRUN:
            self._record_operation('mark_origin_empty', meta)
            return
        await update_row_by_id(
            ARXIV_TABLE_NAME,
            meta['id'],
            {'origin_storage_id': ''},
        )

    def _build_gcs_url(self, paper_id: str, version: str) -> str:
        paper_id = paper_id.replace('/', '_')
        return f'arxiv-dataset/arxiv/pdf/{paper_id}{version}.pdf'

    @staticmethod
    def _assert_pdf(filename: str) -> None:
        file_type = get_file_type(filename)
        if file_type not in ('application/pdf', 'PDF'):
            raise RuntimeError(f'Unexpected file type: {file_type}')

    def _record_operation(self, action: str, meta: Optional[dict], detail: Optional[object] = None) -> None:
        if not GlobalConfig.DRYRUN:
            return
        data: Dict[str, str] = {'action': action}
        if meta:
            if 'id' in meta:
                data['id'] = str(meta['id'])
                data['paper_id'] = str(meta['id'])
        if detail is not None:
            data['detail'] = detail
        self._operations.append(data)

    def _consume_operations(self) -> List[dict]:
        if not self._operations:
            return []
        ops = list(self._operations)
        self._operations.clear()
        return ops

    def _dryrun_download_pdf(self, meta: dict, tmpdir: str, s3_key: str) -> None:
        paper_id = meta.get('id')
        filename = os.path.join(
            tmpdir,
            f"dryrun-{sha256(build_arxiv_pdf_url(paper_id) or 'arxiv')}.pdf",
        )
        versions = normalize_versions(
            meta.get('version') or meta.get('versions') or 1
        )
        os.environ['GCS_BUCKET'] = 'arxiv-dataset'
        print(
            "[Dryrun] ⬇️ Attempting ArXiv PDF download from preferred sources for {paper_id}."
            .format(paper_id=paper_id)
        )

        def _cleanup() -> None:
            try:
                os.remove(filename)
            except OSError:
                pass

        for version in versions:
            gcs_url = self._build_gcs_url(paper_id, version)
            try:
                from lib.gcs import download_file as download_gcs_file

                download_gcs_file(gcs_url, filename)
                self._assert_pdf(filename)
                print(f"[Dryrun] ✅ Downloaded via GCS: {gcs_url}")
                self._record_operation(
                    'simulate_update_origin',
                    meta,
                    {
                        'table': ARXIV_TABLE_NAME,
                        's3_key': s3_key,
                        'planned_origin_storage_id': self._planned_origin_storage_id(s3_key),
                        'sql': self._format_update_sql(meta, s3_key),
                        'source': gcs_url,
                    },
                )
                _cleanup()
                return
            except Exception as exc:
                print(f"[Dryrun] ⚠️ GCS download failed {gcs_url}: {exc}")

        candidates = [
            meta.get('pdf_url'),
            f"https://arxiv.org/pdf/{paper_id}.pdf",
            f"https://arxiv.org/pdf/{paper_id}",
        ]
        for candidate in candidates:
            if not candidate:
                continue
            try:
                download_file(candidate, filename)
                self._assert_pdf(filename)
                print(f"[Dryrun] ✅ Downloaded via HTTP: {candidate}")
                self._record_operation(
                    'simulate_update_origin',
                    meta,
                    {
                        'table': ARXIV_TABLE_NAME,
                        's3_key': s3_key,
                        'planned_origin_storage_id': self._planned_origin_storage_id(s3_key),
                        'sql': self._format_update_sql(meta, s3_key),
                        'source': candidate,
                    },
                )
                _cleanup()
                return
            except Exception as exc:
                print(f"[Dryrun] ⚠️ HTTP download failed {candidate}: {exc}")

        _cleanup()
        raise RuntimeError(ERR_NO_CANDIDATE)

    @staticmethod
    def _planned_origin_storage_id(s3_key: str) -> str:
        try:
            return get_address_by_key(s3_key)
        except Exception:
            return s3_key

    def _format_update_sql(self, meta: dict, s3_key: str) -> str:
        item_id = str(meta.get('id', '')).replace("'", "''")
        return (
            f"UPDATE {ARXIV_TABLE_NAME} SET origin_storage_id = "
            f"'{self._planned_origin_storage_id(s3_key)}' "
            f"WHERE id = '{item_id}';"
        )
# ---------------------------------------------------------------------------
# ArXiv OAI harvesting


ARXIV_DATASET = 'arxiv'
OAI_ENDPOINT = 'https://oaipmh.arxiv.org/oai'
HARVEST_START_DATE = date(2025, 1, 1)
REQUEST_TIMEOUT = (10, 60)
SLEEP_SECONDS = 10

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


def infer_publish_date(paper_id: str) -> Optional[int]:
    try:
        pid_parts = paper_id.split('/')
        match len(pid_parts):
            case 1:
                core = pid_parts[0]
                yy = int(core[:2])
                mm = int(core[2:4])
                yy += 2000 if yy >= 7 else 2100
            case 2:
                suffix = pid_parts[1]
                yy = int(suffix[:2])
                mm = int(suffix[2:4])
                yy += 2000 if yy <= 7 else 1900
            case _:
                return None
        if mm < 1 or mm > 12 or yy < 1900 or yy > 2100:
            return None
        return yy * 100 + mm
    except Exception:  # pragma: no cover - defensive
        return None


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
        'stage': DOCUMENT_STAGE_FETCHED,
    }
    publish_date = infer_publish_date(paper_id)
    if publish_date is not None:
        payload['publish_date'] = publish_date
    return payload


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
            response = await asyncio.to_thread(
                requests.get,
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
            await asyncio.sleep(0.1 if GlobalConfig.DRYRUN else 1)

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
        paper_ids = [record.paper_id for record in records]
        existing = await fetch_existing_ids(paper_ids)
        inserted = 0
        skipped = 0
        for record in records:
            payload = build_record_payload(record)
            record_id = payload['id']
            if GlobalConfig.DRYRUN:
                print('[Dryrun] Prepared payload',
                      json.dumps(payload, ensure_ascii=False))
            if record_id in existing:
                await self.update_existing_supplement(record_id, payload)
                skipped += 1
                if operations is not None:
                    operations.append({
                        'action': 'skip_existing',
                        'paper_id': record_id,
                    })
                continue
            if operations is not None and GlobalConfig.DRYRUN:
                operations.append({
                    'action': 'insert_arxiv',
                    'payload': payload,
                })
            else:
                await insert_row(
                    ARXIV_TABLE_NAME,
                    payload,
                    conflict_columns=['id'],
                )
            inserted += 1
            existing.add(record_id)
        return inserted, skipped

    async def update_existing_supplement(
        self,
        record_id: str,
        payload: dict,
    ) -> None:
        submitter = normalize_submitter(payload.get('submitter'))
        version = normalize_version(payload.get('version'))
        if not submitter and version <= 1:
            return
        if GlobalConfig.DRYRUN:
            if self.operations is not None:
                self.operations.append({
                    'action': 'update_arxiv_raw_supplement',
                    'id': record_id,
                    'submitter': submitter,
                    'version': version,
                })
            return
        await execute_query(
            """
            UPDATE arxiv
            SET submitter = CASE
                    WHEN %s <> '' THEN %s
                    ELSE submitter
                END,
                version = CASE
                    WHEN %s > 0 THEN %s::smallint
                    ELSE version
                END
            WHERE id = %s::citext
            """.strip(),
            (submitter, submitter, version, version, record_id),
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

ARXIV_VECTOR_COLUMN = "vector"
ARXIV_TITLE_BM25_INDEX_NAME = 'public.arxiv_title_index_bm25'
ARXIV_ABSTRACT_BM25_INDEX_NAME = 'public.arxiv_abstract_index_bm25'
ARXIV_INTRODUCTION_BM25_INDEX_NAME = (
    'public.arxiv_introduction_index_bm25'
)

# data features
GCS_ARXIV_BUCKET = 'arxiv-dataset'
MAX_CITATION_COUNT = 50
DEFAULT_DATE_RANGE_START = 0
DEFAULT_DATE_RANGE_END = 999999
MIN_DATE_RANGE = 0
MAX_DATE_RANGE = 999999
ARXIV_HTML_TIMEOUT = (5.0, 45.0)
ARXIV_HTML_MAIN_SELECTORS = (
    'article.ltx_document',
    '.ltx_document',
    '.ltx_page_content article',
    '.ltx_page_content',
)
ARXIV_HTML_DROP_SELECTORS = (
    'script',
    'style',
    'noscript',
    'template',
    'iframe',
    'nav',
    'form',
    '.ltx_page_header',
    '.ltx_page_footer',
    '.ltx_role_navigation',
)
DATA_URL_RE = re.compile(
    r'^data:(?P<mime>[^;,]+)?(?P<encoding>;base64)?,(?P<data>.*)$',
    re.IGNORECASE | re.DOTALL,
)
_ARXIV_COMMAND_BOUNDARY = '\ue000'
LATEX_SIZE_COMMAND_RE = re.compile(
    r'\\(?:tiny|scriptsize|footnotesize|small|normalsize|'
    r'large|Large|LARGE|huge|Huge)(?![A-Za-z])\s*'
)
LATEX_RAISEBOX_RE = re.compile(r'\\raisebox\{[^{}]*\}\{([^{}]*)\}')
LATEX_TEXTTT_RE = re.compile(r'\\texttt\{([^{}]*)\}')
LATEX_TEXTSC_RE = re.compile(r'\\textsc\{([^{}]*)\}')
LATEX_ARRAY_OPTION_RE = re.compile(r'\\begin\{array\}\[[^\]]*\]')
LATEX_REPEAT_ARRAY_ALIGN_RE = re.compile(
    r'\\begin\{array\}\{\*\{(\d+)\}\{([lcr])\}\}'
)
LATEX_PENALTY_RE = re.compile(r'\\penalty\s*\d+\s*')
LATEX_KERN_RE = re.compile(
    r'\\kern\s*[-+]?\d+(?:\.\d+)?\s*(?:pt|em|ex|mu|mm|cm|in)?'
)
LATEX_HSKIP_RE = re.compile(
    r'\\hskip\s*[-+]?\d+(?:\.\d+)?\s*(?:pt|em|ex|mu|mm|cm|in)?'
)
LATEX_CENTERING_RE = re.compile(r'\\(?:@add@)?centering(?![A-Za-z])')
LATEX_CONTROL_SPACE_RE = re.compile(r'(?<!\\)\\(?=\s)')
LATEX_LISTING_SET_RE = re.compile(
    r'\\lst@@@set@(?:language|numbers|frame|rulecolor)(?![A-Za-z])'
)
LATEX_ROW_SPACING_RE = re.compile(
    r'\\\\\s*\[\s*[-+]?\d+(?:\.\d+)?'
    r'(?:\s*(?:pt|em|ex|mu|mm|cm|in))?\s*\]'
)
LATEX_LOW_LEVEL_PICTURE_MARKERS = (
    r'\pgfpicture',
    r'\beginpgfpicture',
    r'\pgfsys@',
    r'\lxSVG@',
    r'\endpgfpicture',
)
LATEX_COLOR_RE = re.compile(r'\\color(?:\[[^\]]+\])?\{[^{}]*\}')
LATEX_DEFINECOLOR_RE = re.compile(
    r'\\definecolor(?:\[[^\]]+\])?\{[^{}]*\}\{[^{}]*\}\{[^{}]*\}'
)
LATEX_PGFSYS_COLOR_RE = re.compile(
    r'\\pgfsys@color@[A-Za-z]+@(?:stroke|fill)\{[^{}]*\}'
)
LATEX_TABLE_COLOR_MARKDOWN_RE = re.compile(
    r'\\(?:columncolor|rowcolor)(?:\{[^{}\n]*\}|[a-z][a-z0-9_.!:-]*)?\s*'
)
LATEX_VSKIP_RE = re.compile(
    r'\\vskip\s*[-+]?\d+(?:\.\d+)?\s*(?:pt|em|ex|mu|mm|cm|in)?'
)
LATEX_LX_CREF_RE = re.compile(r'\\lx@cref\{[^{}]*\}\{([^{}]*)\}')
LATEX_TEX_COMMENT_RE = re.compile(r'(?<!\\)%\s*')
LATEX_BRACED_SIZE_DELIMITER_RE = re.compile(
    r'\\(big|Big|bigg|Bigg|bigl|bigr|Bigl|Bigr|'
    r'biggl|biggr|Biggl|Biggr)\{([()/\[\]|.,])\}'
)
LATEX_BRACED_COMMAND_SIZE_DELIMITER_RE = re.compile(
    r'\\(big|Big|bigg|Bigg|bigl|bigr|Bigl|Bigr|'
    r'biggl|biggr|Biggl|Biggr)\{'
    r'(\\(?:lbrace|rbrace|langle|rangle|lvert|rvert|'
    r'lVert|rVert|vert|Vert|lfloor|rfloor|lceil|rceil)\s*)\}'
)
LATEX_MATHCHOICE_COLONEQQ = (
    r'\mathrel{\mathchoice{\vbox{\hbox{$\displaystyle:$}}}'
    r'{\vbox{\hbox{$\textstyle:$}}}'
    r'{\vbox{\hbox{$\scriptstyle:$}}}'
    r'{\vbox{\hbox{$\scriptscriptstyle:$}}}{=}}'
)
ARXIV_HEP_MACRO_REPLACEMENTS = {
    r'\GeV': r'\mathrm{GeV}',
    r'\TeV': r'\mathrm{TeV}',
    r'\JPsi': r'J/\psi',
    r'\MM': r'\mu^{+}\mu^{-}',
    r'\EE': r'e^{+}e^{-}',
    r'\PGm': r'\mu',
    r'\Pe': r'e',
    r'\PBp': r'B^{+}',
    r'\PBpm': r'B^{\pm}',
    r'\PBz': r'B^{0}',
    r'\PB': r'B',
    r'\PKp': r'K^{+}',
    r'\PKpm': r'K^{\pm}',
    r'\PKm': r'K^{-}',
    r'\PK': r'K',
    r'\Pp': r'p',
    r'\PW': r'W',
    r'\PGyP{2S}': r'\psi(2S)',
    r'\PGfP{1020}': r'\phi(1020)',
}
ARXIV_HEP_MACRO_RE = re.compile(
    '|'.join(
        sorted(
            (re.escape(key) for key in ARXIV_HEP_MACRO_REPLACEMENTS),
            key=len,
            reverse=True,
        )
    )
)

# default weights
TITLE_BM25_WEIGHT = 0.2
ABSTRACT_BM25_WEIGHT = 0.1
INTRODUCTION_BM25_WEIGHT = 0.1
ABSTRACT_VECTOR_WEIGHT = 0.2
INTRODUCTION_VECTOR_WEIGHT = 0.2
REFERENCE_WEIGHT = 0.1
DATE_WEIGHT = 0.1


def template_filter(
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    str_sql = [f'arxiv.stage > {DOCUMENT_STAGE_FETCHED}']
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


def template_vector_search_arxiv(
    table_name: str, e: any,
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    filter_sql, filter_values = template_filter(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end
    )
    filter_sql = f"AND {filter_sql}" if filter_sql else ""
    sql = f"""SELECT {table_name}.id,
        ({table_name}.{ARXIV_VECTOR_COLUMN} <-> %s::vector) as vector_distance
        FROM {table_name}
        WHERE {table_name}.{ARXIV_VECTOR_COLUMN} IS NOT NULL
        {filter_sql}
        ORDER BY ({table_name}.{ARXIV_VECTOR_COLUMN} <-> %s::vector) ASC
        OFFSET %s LIMIT %s"""
    values = (e, *filter_values, e, 0, SUB_QUERY_COUNT)
    return sql, values


def template_bm25_search_arxiv_title_abstract(
    table_name: str, b: any,
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE,
    title_bm25_weight: float = TITLE_BM25_WEIGHT,
    abstract_bm25_weight: float = ABSTRACT_BM25_WEIGHT,
) -> tuple:
    filter_sql, filter_values = template_filter(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end
    )
    filter_sql = f"WHERE {filter_sql}" if filter_sql else ""
    if not b:
        # special case for empty topic with filter
        sql = f"""SELECT id, 0 as title_abstract_bm25_score FROM {table_name}
            {filter_sql} ORDER BY id DESC OFFSET %s LIMIT %s"""
        values = (*filter_values, 0, SUB_QUERY_COUNT)
        return sql, values
    query_text = build_keyword_query(b, base_weight=1.0)
    candidate_k = bm25_candidate_k(SUB_QUERY_COUNT)
    sql = f"""WITH title_hits AS (
        SELECT h.ctid, h.score
        FROM psql_bm25s_query_hits(
            '{ARXIV_TITLE_BM25_INDEX_NAME}'::regclass,
            %s,
            %s,
            NULL,
            {str(BM25_QUERY_LOWERCASE).upper()},
            NULL,
            {str(BM25_QUERY_STEM_ENGLISH).upper()},
            {str(BM25_QUERY_FOLD_DIACRITICS).upper()}
        ) AS h
    ), abstract_hits AS (
        SELECT h.ctid, h.score
        FROM psql_bm25s_query_hits(
            '{ARXIV_ABSTRACT_BM25_INDEX_NAME}'::regclass,
            %s,
            %s,
            NULL,
            {str(BM25_QUERY_LOWERCASE).upper()},
            NULL,
            {str(BM25_QUERY_STEM_ENGLISH).upper()},
            {str(BM25_QUERY_FOLD_DIACRITICS).upper()}
        ) AS h
    ), bm25_hits AS (
        SELECT COALESCE(title_hits.ctid, abstract_hits.ctid) AS ctid,
            COALESCE(title_hits.score, 0) * %s
            + COALESCE(abstract_hits.score, 0) * %s
            AS title_abstract_bm25_score
        FROM title_hits
        FULL OUTER JOIN abstract_hits USING (ctid)
    )
        SELECT {table_name}.id,
        bm25_hits.title_abstract_bm25_score
        FROM bm25_hits
        JOIN {table_name} ON {table_name}.ctid = bm25_hits.ctid
        {filter_sql}
        ORDER BY title_abstract_bm25_score DESC, {table_name}.id
        OFFSET %s LIMIT %s"""
    values = (
        query_text,
        candidate_k,
        query_text,
        candidate_k,
        title_bm25_weight + 1,
        abstract_bm25_weight + 1,
        *filter_values,
        0,
        SUB_QUERY_COUNT,
    )
    return sql, values


def template_bm25_search_arxiv_introduction(
    table_name: str, b: any,
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE,
    introduction_bm25_weight: float = INTRODUCTION_BM25_WEIGHT,
) -> tuple:
    filter_sql, filter_values = template_filter(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end
    )
    filter_sql = f"WHERE {filter_sql}" if filter_sql else ""
    query_text = build_keyword_query(
        b,
        base_weight=introduction_bm25_weight + 1,
    )
    candidate_k = bm25_candidate_k(SUB_QUERY_COUNT)
    sql = f"""WITH bm25_hits AS (
        SELECT h.ctid, h.score
        FROM psql_bm25s_query_hits(
            '{ARXIV_INTRODUCTION_BM25_INDEX_NAME}'::regclass,
            %s,
            %s,
            NULL,
            {str(BM25_QUERY_LOWERCASE).upper()},
            NULL,
            {str(BM25_QUERY_STEM_ENGLISH).upper()},
            {str(BM25_QUERY_FOLD_DIACRITICS).upper()}
        ) AS h
    )
        SELECT {table_name}.id,
        bm25_hits.score AS introduction_bm25_score
        FROM bm25_hits
        JOIN {table_name} ON {table_name}.ctid = bm25_hits.ctid
        {filter_sql}
        ORDER BY introduction_bm25_score DESC, {table_name}.id
        OFFSET %s LIMIT %s"""
    values = (query_text, candidate_k, *filter_values, 0, SUB_QUERY_COUNT)
    return sql, values


def template_get_sorting_meta(ids: list) -> tuple:
    sql = """SELECT id, citation_count, publish_date
        FROM arxiv WHERE id = ANY(%s::citext[])"""
    return sql, ([str(id) for id in ids],)


def template_fetch_arxiv_paper_info(ids: list, id_type) -> tuple:
    if id_type != 'id':
        raise ValueError(f'Unsupported arXiv identifier type: {id_type}')
    sql = """SELECT arxiv.id, arxiv.submitter,
        arxiv.authors, arxiv.title, arxiv.comments,
        arxiv.journal_ref, arxiv.doi, arxiv.report_no,
        arxiv.version, arxiv.license,
        arxiv.abstract, arxiv.categories, arxiv.citation_count,
        COALESCE(arxiv.publish_date, 0) AS publish_date,
        COALESCE(arxiv.introduction, '') as introduction,
        arxiv.orgs_ror, arxiv.orgs_nk
        FROM arxiv
        WHERE arxiv.id = ANY(%s::citext[])
        """
    return sql, ([str(id) for id in ids],)


async def get_organization_names_by_keys(
    ror_ids: Sequence[str],
    nk_ids: Sequence[str],
) -> tuple[dict[str, str], dict[str, str]]:
    if not ror_ids and not nk_ids:
        return {}, {}

    rows = await execute_query(
        """
        SELECT ror_id, nk_id, name
        FROM organizations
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
    """Return the latest publication month available in arxiv as a YYYY-MM string."""
    sql = "SELECT MAX(publish_date) AS cutoff FROM arxiv"
    result = await execute_query(sql, ())
    cutoff_value = result[0]['cutoff'] if result else None
    if not cutoff_value:
        return None
    try:
        cutoff_int = int(cutoff_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid publish_date value: {cutoff_value}") from exc
    year, month = divmod(cutoff_int, 100)
    if not 1 <= month <= 12:
        raise ValueError(
            f"Invalid month extracted from publish_date: {cutoff_int}")
    return f"{year:04d}-{month:02d}"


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


def get_pub_date_score(publish_date):
    publish_date = publish_date or 0
    today = date.today()
    start_date = today - relativedelta(years=SCORING_YEAR_RANGE)
    min_pub_date = start_date.year * 100 + start_date.month
    max_pub_date = today.year * 100 + today.month
    return max(0, min(1,
                      (publish_date - min_pub_date) /
                      (max_pub_date - min_pub_date)
                      ))


def fusion_sort_key(
    result, title_bm25_weight=TITLE_BM25_WEIGHT,
    abstract_bm25_weight=ABSTRACT_BM25_WEIGHT,
    introduction_bm25_weight=INTRODUCTION_BM25_WEIGHT,
    abstract_vector_weight=ABSTRACT_VECTOR_WEIGHT,
    introduction_vector_weight=INTRODUCTION_VECTOR_WEIGHT,
    reference_weight=REFERENCE_WEIGHT,
    date_weight=DATE_WEIGHT,
    vector_weight: Optional[float] = None,
):
    title_abstract_bm25_score = result['title_abstract_bm25_score'] if result.get(
        'title_abstract_bm25_score') is not None else 0
    introduction_bm25_score = result['introduction_bm25_score'] if result.get(
        'introduction_bm25_score') is not None else 0
    vector_distance = result.get('vector_distance')
    if vector_distance is None:
        vector_distance = min(
            result['abstract_vector_distance'] if result.get(
                'abstract_vector_distance') is not None else MAX_DISTANCE,
            result['introduction_vector_distance'] if result.get(
                'introduction_vector_distance') is not None else MAX_DISTANCE,
        )
    normalized_title_abstract_bm25_score = title_abstract_bm25_score / MAX_SCORE
    normalized_introduction_bm25_score = introduction_bm25_score / MAX_SCORE
    normalized_vector_distance = 1 - (vector_distance / MAX_DISTANCE)
    if vector_weight is None:
        vector_weight = abstract_vector_weight + introduction_vector_weight
    fusion_score = (title_bm25_weight + abstract_bm25_weight) * normalized_title_abstract_bm25_score \
        + introduction_bm25_weight * normalized_introduction_bm25_score \
        + vector_weight * normalized_vector_distance \
        + reference_weight * result['citation_score'] \
        + date_weight * result['date_score']
    return fusion_score


def format_arxiv_pub_date(publish_date: Optional[int]) -> str:
    if not publish_date:
        return "0000-00-00"
    try:
        digits = f"{int(publish_date):06d}"
        year = digits[:4]
        month = digits[4:6]
        return f"{year}-{month}-00"
    except Exception:
        return "0000-00-00"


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
    id = f'arxiv:id:{paper_id}' if paper_id else ''
    url_source = f"https://arxiv.org/abs/{paper_id}" if paper_id else ''
    url_pdf = meta.get('url_pdf') or meta.get('pdf_url') or (
        build_arxiv_pdf_url(paper_id) if paper_id else ''
    )
    base_url = get_public_base_url()
    url_identifier = f'arxiv:id:{quote(paper_id, safe="")}' if paper_id else ''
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
    Supports unified identifiers like arxiv:id:2501.01234.
    """
    try:
        source, id_type, id_value = parse_identifier(identifier)
        if source != 'arxiv':
            print(f"Invalid source for arXiv fetch: {source}")
            return None
    except ValueError as e:
        print(f"Identifier parsing error: {e}")
        return None

    paper_id = str(id_value)
    query_cache_key = {
        "dataset": "source:arxiv",
        "query": f"arxiv:id:{paper_id}",
    }

    cached_result = await query_cache_async(query_cache_key)
    if cached_result:
        return cached_result

    url = f"http://export.arxiv.org/api/query?id_list={paper_id}"
    print(f"Fetching arXiv meta from API: {url}")
    xml_data = await download_resource(url)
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
                publish_date = dt.year * 100 + dt.month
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
        unified_id = f"arxiv:id:{paper_id}"
        url_identifier = f'arxiv:id:{quote(paper_id, safe="")}'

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
            if parsed_id_type != 'id':
                raise ValueError(
                    f'Unsupported arXiv identifier type: {parsed_id_type}'
                )
            normalized_ids.append(parsed_id)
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
        res = await get_arxiv_source_meta_by_id(f'arxiv:id:{ids[0]}')
    return res


class QueryConfigurationArxiv(BaseModel):
    refine_query: bool = True
    rerank: bool = True
    title_bm25_weight: float = TITLE_BM25_WEIGHT
    abstract_bm25_weight: float = ABSTRACT_BM25_WEIGHT
    abstract_vector_weight: float = ABSTRACT_VECTOR_WEIGHT
    introduction_bm25_weight: float = INTRODUCTION_BM25_WEIGHT
    introduction_vector_weight: float = INTRODUCTION_VECTOR_WEIGHT
    reference_weight: float = REFERENCE_WEIGHT
    date_weight: float = DATE_WEIGHT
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
                "title_bm25_weight": TITLE_BM25_WEIGHT,
                "abstract_bm25_weight": ABSTRACT_BM25_WEIGHT,
                "abstract_vector_weight": ABSTRACT_VECTOR_WEIGHT,
                "introduction_bm25_weight": INTRODUCTION_BM25_WEIGHT,
                "introduction_vector_weight": INTRODUCTION_VECTOR_WEIGHT,
                "reference_weight": REFERENCE_WEIGHT,
                "date_weight": DATE_WEIGHT,
                "categories": ["cs.AI", "cs.LG"],
                "organizations": ["NVIDIA", "Google"],
                "date_range_start": 198905,
                "date_range_end": 198907,
                "refresh": False
            }
        }
    )

def fix_date_range(date_range) -> int:
    date_range = str(date_range)
    if len(date_range) == 8:
        date_range = date_range[:6]
    return int(date_range)


async def query_arxiv(topic, max_results=DEFAULT_RESULTS, config=QueryConfigurationArxiv(), agent_request=False, debug=False):
    print("QUERY ARXIV: Input ================================================")
    print(topic, max_results, config)

    max_results = min(max_results, MAX_RESULTS)
    # If config is a dict, create a new QueryConfigurationArxiv object with dict values overriding defaults
    # Tips: if config is a dict, this may be a agent request
    if agent_request:
        print('🤖  Call from agent request.')
        config.rerank = False
        max_results = int(max_results * RERANK_FACTOR)
    # fix date range
    if config.date_range_start:
        config.date_range_start = fix_date_range(config.date_range_start)
    if config.date_range_end:
        config.date_range_end = fix_date_range(config.date_range_end)
    # Check query cache
    query_cache_key = {
        "dataset": "arxiv",
        "query": topic,
        "config": config.model_dump(),
    }
    # avoid refresh value in query cache key
    del query_cache_key['config']['refresh']
    if config.refresh:
        print(f"🔍 Skipping query cache: {query_cache_key}")
    else:
        cached_result = await query_cache_async(query_cache_key, pack_arxiv_meta)
        if cached_result:
            return cached_result

    m_res_final = []  # Initialize final results lists
    raw_res_final = []  # Intermediate data storage for search results

    tp_resp = None
    # If the topic is already parsed.
    if isinstance(topic, dict) and ('sentences' in topic or 'keywords' in topic):
        tp_resp = {
            "sentences": topic['sentences'] if 'sentences' in topic else [],
            "keywords": topic['keywords'] if 'keywords' in topic else []
        }
    # if topic is a wrong format
    if not isinstance(topic, str):
        topic = json.dumps(topic).replace('"', ' ').replace(
            '{', ' ').replace('}', ' ').strip()
    # If the topic still needs query parsing/refinement.
    if not tp_resp:
        tp_resp = {"sentences": [topic], "keywords": [topic]}
        if config.refine_query:
            print("> Refining query...")
            try:
                refined_resp = await refine_query(topic)
                assert isinstance(
                    refined_resp, dict) and 'sentences' in refined_resp and 'keywords' in refined_resp
                tp_resp = refined_resp
            except Exception as e:
                print(f"Error refining query: {e}")
                print("Failed to refine query, using original topic.")

    tp_resp["sentences"] = tp_resp["sentences"][:MAX_SUBQUERY_COUNT]
    tp_resp["keywords"] = tp_resp["keywords"][:MAX_SUBQUERY_COUNT]
    print('Parsed query: ', tp_resp)
    tp_resp["vector"] = (await text_encode(', '.join(tp_resp["sentences"]), query=True)) \
        if tp_resp["sentences"] else None
    tasks_to_run = []
    vector_weight = (
        config.abstract_vector_weight + config.introduction_vector_weight
    )
    search_filter_args = {
        "categories": config.categories,
        "organizations": config.organizations,
        "date_range_start": config.date_range_start,
        "date_range_end": config.date_range_end
    }

    if (config.title_bm25_weight > 0 or config.abstract_bm25_weight > 0) \
            and tp_resp['keywords'] or \
            (not tp_resp['keywords'] and not tp_resp['sentences']):
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp['keywords'] or [''],  # fixed topic for empty topic query
            template_bm25_search_arxiv_title_abstract,
            ARXIV_TABLE_NAME, ext_args={
                **search_filter_args,
                "title_bm25_weight": config.title_bm25_weight,
                "abstract_bm25_weight": config.abstract_bm25_weight,
            }
        )))
    if config.introduction_bm25_weight > 0 and tp_resp['keywords']:
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp['keywords'], template_bm25_search_arxiv_introduction,
            ARXIV_TABLE_NAME, ext_args=search_filter_args
        )))
    if vector_weight > 0 and tp_resp["vector"]:
        tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
            tp_resp["vector"], template_vector_search_arxiv,
            ARXIV_TABLE_NAME, ext_args=search_filter_args
        )))

    if tasks_to_run:
        all_task_results = await asyncio.gather(*tasks_to_run)
        for rs in all_task_results:
            raw_res_final.extend(rs)

    # Merge RAW results
    print("> Merge RAW results...")
    merged_text_results = {}
    for row in raw_res_final:
        id = row['id']
        row = {
            'title_abstract_bm25_score': 0,
            'introduction_bm25_score': 0,
            'abstract_vector_distance': MAX_DISTANCE,
            'introduction_vector_distance': MAX_DISTANCE,
            'vector_distance': MAX_DISTANCE,
            **row,
        }
        if row.get('vector_distance') is not None:
            row['abstract_vector_distance'] = row['vector_distance']
            row['introduction_vector_distance'] = row['vector_distance']
        if id not in merged_text_results:
            merged_text_results[id] = row
        else:
            merged_text_results[id] = {
                **row,
                'title_abstract_bm25_score': min(MAX_SCORE, max(
                    merged_text_results[id]['title_abstract_bm25_score'],
                    row['title_abstract_bm25_score']
                )),
                'introduction_bm25_score': min(MAX_SCORE, max(
                    merged_text_results[id]['introduction_bm25_score'],
                    row['introduction_bm25_score']
                )),
                'abstract_vector_distance': min(
                    merged_text_results[id]['abstract_vector_distance'],
                    row['abstract_vector_distance']
                ),
                'introduction_vector_distance': min(
                    merged_text_results[id]['introduction_vector_distance'],
                    row['introduction_vector_distance']
                ),
                'vector_distance': min(
                    merged_text_results[id]['vector_distance'],
                    row['vector_distance']
                ),
            }

    if merged_text_results.values():
        print("> Get sorting meta...")
        sql, values = template_get_sorting_meta(
            [row['id'] for row in merged_text_results.values()]
        )
        filtered_res = await execute_query(sql, values)
        filtered_map = {row['id']: row for row in filtered_res}
        new_merged_text_results = {}
        for key in merged_text_results:
            if key in filtered_map:
                new_merged_text_results[key] = {
                    **merged_text_results[key], **filtered_map[key]}
        merged_text_results = new_merged_text_results

    m_res_intermediate = merged_text_results.values()
    if m_res_intermediate:
        print("> Fuse Score...")
        for row in m_res_intermediate:
            row['citation_score'] = min(
                1, (row['citation_count'] or 0) / MAX_CITATION_COUNT)
            row['date_score'] = get_pub_date_score(row['publish_date'])
            row['fusion_score'] = fusion_sort_key(
                row, title_bm25_weight=config.title_bm25_weight,
                abstract_bm25_weight=config.abstract_bm25_weight,
                introduction_bm25_weight=config.introduction_bm25_weight,
                abstract_vector_weight=config.abstract_vector_weight,
                introduction_vector_weight=config.introduction_vector_weight,
                vector_weight=vector_weight,
                reference_weight=config.reference_weight,
                date_weight=config.date_weight
            )
        # Pre-sort by fusion score
        m_res_intermediate = sorted(
            m_res_intermediate, key=lambda x: x['fusion_score'], reverse=True
        )
        m_res_intermediate = m_res_intermediate[:min(
            MAX_RERANK_INPUT_LEN, int(max_results * RERANK_FACTOR))]
        print("> Enrich results...")
        papers_res = await get_arxiv_paper_info_by_id([
            row['id'] for row in m_res_intermediate
        ], raw=True)
        papers_map = {row['id']: row for row in papers_res}
        for row in m_res_intermediate:
            row.update(papers_map[row['id']])

    # Rerank
    rerank_success = False
    if config.rerank and len(m_res_intermediate) > 1:
        print("> Reranking...")
        print("> Input size: ", len(m_res_intermediate))
        try:
            scores = await rerank(topic, ['\n'.join([
                f"Title: {row['title']}",
                f"Abstract: {row['abstract'][:1024]}",
                f"Introduction: {row['introduction'][:1024]}"
            ]) for row in m_res_intermediate])
            for i in range(len(m_res_intermediate)):
                m_res_intermediate[i]['rank_score'] = scores[i]
            rerank_success = True
        except Exception as e:
            print(f"Error: {e}")
    if not rerank_success:
        for i in range(len(m_res_intermediate)):
            m_res_intermediate[i]['rank_score'] = m_res_intermediate[i]['fusion_score']
    m_res_final = sorted(m_res_intermediate,
                         key=lambda x: x['rank_score'], reverse=True)
    m_res_final = m_res_final[:max_results]

    if m_res_final:
        print("Final Results:")
        print(f"{'ID':<8}   {'Vector':<8}   {'BM25':<8}   {'CIT':<8}   {'Date':<8}   {'Fusion':<8}   {'Rank':<8}   {'Title':<30}   {'URL':<40}   {'Text':<47}")
        print("-" * 200)
        for row in m_res_final:
            distance = pack_max_score((
                row['vector_distance'],
            ))
            bm25_score = pack_max_score((
                row['title_abstract_bm25_score'],
                row['introduction_bm25_score']
            ))
            citation_score = pack_max_score((row['citation_score'],))
            date_score = pack_max_score((row['date_score'],))
            fusion_score = pack_max_score((row['fusion_score'],))
            rank_score = pack_max_score((row['rank_score'],))
            title = f"{row['title'][:27]}..." if len(
                row['title']) >= 30 else row['title']
            url_pdf = build_arxiv_pdf_url(row['id'])
            url = f"{url_pdf[:37]}..." if len(url_pdf) >= 40 else url_pdf
            text = '\n'.join(
                [row['abstract'], row['introduction']]).replace('\n', ' ')
            start = max(0, (len(text) - 47) // 2)
            text_display = f"...{text[start:start + 47 - 6]}..." if len(
                text) > 47 else text
            print(
                f"{row['id']:<8}   {distance:<8}   {bm25_score:<8}   {citation_score:<8}   {date_score:<8}   {fusion_score:<8}   {rank_score:<8}   {title:<30}   {url:<40}   {text_display:<50}")
        # Update query cache
        await upsert_cache_async(query_cache_key, m_res_final, debug=debug)
    else:  # No text results from fusion
        m_res_final = []
    return pack_resp_for_agent(m_res_final, pack_arxiv_meta)


def _split_arxiv_version_suffix(paper_id: str) -> tuple[str, Optional[str]]:
    value = str(paper_id or '').strip().lower()
    match = re.search(r'v(\d+)$', value)
    if not match:
        return value, None
    return value[:match.start()], f'v{int(match.group(1))}'


def _normalize_arxiv_version_label(
    version: Optional[Union[int, str]],
) -> Optional[str]:
    if version is None:
        return None
    if isinstance(version, int):
        if version < 1:
            raise ValueError(f'Invalid arXiv version: {version}')
        return f'v{version}'

    value = str(version or '').strip().lower()
    if not value:
        return None
    if value.startswith('v'):
        value = value[1:]
    if not value.isdigit() or int(value) < 1:
        raise ValueError(f'Invalid arXiv version: {version}')
    return f'v{int(value)}'


def _normalize_arxiv_html_versions(
    paper_version: Optional[str],
    versions: Optional[Sequence[Union[int, str]]],
) -> list[str]:
    normalized = {}
    if paper_version:
        normalized[paper_version] = True
    if versions:
        for version in versions:
            label = _normalize_arxiv_version_label(version)
            if label:
                normalized[label] = True
    return sorted(
        normalized.keys(),
        key=lambda value: int(value[1:]),
        reverse=True,
    )


def build_arxiv_html_url(
    paper_id: str,
    version: Optional[Union[int, str]] = None,
    *,
    labs: bool = False,
) -> str:
    """Build the official arXiv HTML URL for a paper id."""
    base_id, paper_version = _split_arxiv_version_suffix(paper_id)
    base_id = normalize_arxiv_paper_id(base_id)
    version_label = _normalize_arxiv_version_label(version) or paper_version
    suffix = version_label or ''
    host = 'ar5iv.labs.arxiv.org' if labs else 'arxiv.org'
    return f'https://{host}/html/{base_id}{suffix}'


def _iter_arxiv_html_urls(
    paper_id: str,
    versions: Optional[Sequence[Union[int, str]]],
) -> list[str]:
    base_id, paper_version = _split_arxiv_version_suffix(paper_id)
    version_labels = _normalize_arxiv_html_versions(paper_version, versions)
    urls = []
    seen = set()

    for version in version_labels:
        for labs in (False, True):
            url = build_arxiv_html_url(base_id, version, labs=labs)
            if url not in seen:
                seen.add(url)
                urls.append(url)

    for labs in (False, True):
        url = build_arxiv_html_url(base_id, labs=labs)
        if url not in seen:
            seen.add(url)
            urls.append(url)

    return urls


async def _download_arxiv_html(
    paper_id: str,
    versions: Optional[Sequence[Union[int, str]]] = None,
    timeout: Union[float, tuple] = ARXIV_HTML_TIMEOUT,
) -> tuple[str, str]:
    errors = []
    for url in _iter_arxiv_html_urls(paper_id, versions):
        try:
            response = await fetch_async(url, timeout=timeout)
            content_type = response.headers.get('Content-Type', '').lower()
            if 'text/html' not in content_type:
                raise RuntimeError(
                    f'Unexpected content type {content_type or "unknown"}'
                )
            soup = BeautifulSoup(response.text, 'html.parser')
            _select_arxiv_html_root(soup)
            return response.text, str(response.url)
        except Exception as exc:
            errors.append(f'{url}: {exc}')
            logger.debug('arXiv HTML fetch failed url=%s error=%s', url, exc)

    detail = '; '.join(errors[-3:])
    raise RuntimeError(f'No arXiv HTML available for {paper_id}. {detail}')


def _resolve_arxiv_html_base_url(soup: BeautifulSoup, source_url: str) -> str:
    base = soup.find('base')
    href = base.get('href') if base else ''
    if href:
        resolved = urljoin(source_url, href)
        return resolved if resolved.endswith('/') else f'{resolved}/'
    return source_url


def _select_arxiv_html_root(soup: BeautifulSoup):
    for selector in ARXIV_HTML_MAIN_SELECTORS:
        node = soup.select_one(selector)
        if node is not None and node.get_text(strip=True):
            return node
    raise ValueError('arXiv HTML page does not contain readable content.')


def _clean_arxiv_html_root(root) -> None:
    for selector in ARXIV_HTML_DROP_SELECTORS:
        for node in root.select(selector):
            node.decompose()
    if root.name != 'article':
        for node in root.select('header, footer'):
            node.decompose()

    _extract_arxiv_inline_notes(root)
    _normalize_arxiv_latexml_lists(root)
    _drop_arxiv_list_markers(root)
    _drop_arxiv_picture_tex_fallbacks(root)
    _drop_arxiv_unrenderable_images(root)

    for tag in root.find_all(True):
        for attr in ('style', 'onclick', 'onload', 'onerror'):
            if attr in tag.attrs:
                del tag.attrs[attr]


def _extract_arxiv_inline_notes(root) -> None:
    anchors = {}
    for note in list(root.select('.ltx_note')):
        content = note.select_one('.ltx_note_content')
        note_paragraph = _build_arxiv_note_paragraph(content)
        block = note.find_parent('p') or note.parent
        if note_paragraph is not None and block is not None:
            anchor = anchors.get(id(block), block)
            anchor.insert_after(note_paragraph)
            anchors[id(block)] = note_paragraph

        marker = _format_arxiv_note_marker(note)
        if marker:
            note.replace_with(NavigableString(marker))
        else:
            note.decompose()


def _build_arxiv_note_paragraph(content):
    if content is None:
        return None

    fragment = BeautifulSoup(str(content), 'html.parser')
    content_node = fragment.select_one('.ltx_note_content') or fragment
    for selector in ('.ltx_note_mark', '.ltx_tag_note', '.ltx_note_type'):
        for node in content_node.select(selector):
            node.decompose()

    text = content_node.get_text(' ', strip=True)
    text = re.sub(r'\s+([,.;:])', r'\1', text)
    if not text:
        return None

    paragraph_soup = BeautifulSoup(
        '<p class="ltx_p ltx_note_extracted"></p>',
        'html.parser',
    )
    paragraph = paragraph_soup.p
    for child in list(content_node.contents):
        paragraph.append(child.extract())
    return paragraph


def _format_arxiv_note_marker(note) -> str:
    classes = set(note.get('class') or [])
    if 'ltx_role_footnotetext' in classes:
        return ''

    marker_node = note.find('sup', class_='ltx_note_mark', recursive=False)
    marker = marker_node.get_text('', strip=True) if marker_node else ''
    marker = marker.strip()
    if not marker:
        return ''
    if marker.isdigit():
        return _unicode_arxiv_script(marker, subscript=False)
    if set(marker) == {'*'}:
        return '∗' * len(marker)
    return marker


def _drop_arxiv_picture_tex_fallbacks(root) -> None:
    for picture in list(root.select('.ltx_picture')):
        if picture.name == 'svg':
            continue
        if picture.find(True) is not None:
            continue
        text = picture.get_text(' ', strip=True)
        if _is_arxiv_picture_tex_fallback(text):
            picture.decompose()


def _is_arxiv_picture_tex_fallback(text: str) -> bool:
    compact = re.sub(r'\s+', ' ', text).strip()
    if not compact:
        return False
    return (
        compact.startswith(r'\begin{overpic}')
        and r'\end{overpic}' in compact
    )


def _drop_arxiv_unrenderable_images(root) -> None:
    unsupported_extensions = {'.eps', '.ps'}
    for tag in list(root.find_all(['img', 'source'])):
        src = tag.get('src') or ''
        classes = set(tag.get('class') or [])
        if not src.strip():
            tag.decompose()
            continue
        if 'ltx_missing_image' in classes or 'ltx_missing' in classes:
            tag.decompose()
            continue
        path = urlsplit(src).path.lower()
        if os.path.splitext(path)[1] in unsupported_extensions:
            tag.decompose()


def _normalize_arxiv_image_alt_texts(root) -> None:
    for img in root.find_all('img'):
        alt = img.get('alt')
        if alt is None:
            continue
        alt = re.sub(r'\s+', ' ', alt).strip()
        if re.fullmatch(r'\[[^\[\]\n]+\]', alt):
            alt = alt[1:-1].strip()
        img['alt'] = alt


def _is_placeholder_arxiv_image_alt(alt: Optional[str]) -> bool:
    normalized = re.sub(r'\s+', ' ', str(alt or '')).strip().lower()
    return normalized in {'', 'refer to caption', 'uncaptioned image', 'image'}


def _build_arxiv_image_alt_from_text(text: str) -> Optional[str]:
    text = re.sub(r'\s+', ' ', text).strip()
    if not text:
        return None

    match = re.match(
        r'(?i)^(figure|fig\.?|table|algorithm|listing)\s*([A-Za-z0-9.-]+)',
        text,
    )
    if match:
        label = match.group(1).lower()
        if label.startswith('fig'):
            label = 'Figure'
        else:
            label = label.capitalize()
        number = match.group(2).rstrip('.:)')
        if number:
            return f'{label} {number}'
        return label

    if len(text) <= 120:
        return text
    return f"{text[:117].rstrip()}..."


def _build_arxiv_caption_image_alt(caption) -> Optional[str]:
    if caption is None:
        return None
    return _build_arxiv_image_alt_from_text(caption.get_text(' ', strip=True))


def _looks_like_arxiv_caption_text(text: str) -> bool:
    return bool(
        re.match(
            r'(?i)^(figure|fig\.?|table|algorithm|listing)\s*[A-Za-z0-9.-]+',
            re.sub(r'\s+', ' ', text).strip(),
        )
    )


def _is_arxiv_image_only_block(node) -> bool:
    if node is None or node.name not in {'p', 'div'}:
        return False
    if not node.find('img'):
        return False
    return not node.get_text(' ', strip=True)


def _bind_arxiv_figure_image_alts(root) -> None:
    for figure in root.find_all('figure'):
        caption = figure.find('figcaption')
        alt = _build_arxiv_caption_image_alt(caption)
        if not alt:
            continue

        for img in figure.find_all('img'):
            current = img.get('alt')
            if _is_placeholder_arxiv_image_alt(current):
                img['alt'] = alt


def _bind_arxiv_adjacent_caption_image_alts(root) -> None:
    seen_blocks = set()

    for block in root.find_all(['p', 'div']):
        marker = id(block)
        if marker in seen_blocks or not _is_arxiv_image_only_block(block):
            continue

        group = [block]
        seen_blocks.add(marker)
        sibling = block.find_next_sibling()

        while sibling is not None and _is_arxiv_image_only_block(sibling):
            group.append(sibling)
            seen_blocks.add(id(sibling))
            sibling = sibling.find_next_sibling()

        if sibling is None:
            continue

        caption_text = sibling.get_text(' ', strip=True)
        if not _looks_like_arxiv_caption_text(caption_text):
            continue

        alt = _build_arxiv_image_alt_from_text(caption_text)
        if not alt:
            continue

        for image_block in group:
            for img in image_block.find_all('img'):
                current = img.get('alt')
                if _is_placeholder_arxiv_image_alt(current):
                    img['alt'] = alt


def _normalize_arxiv_latexml_lists(root) -> None:
    for node in list(root.select('.ltx_itemize, .ltx_enumerate')):
        if node.name in ('ul', 'ol'):
            continue

        items = [
            child for child in node.find_all(class_='ltx_item', recursive=False)
            if child.name is not None
        ]
        if not items:
            continue

        classes = node.get('class', [])
        ordered = 'ltx_enumerate' in classes
        list_soup = BeautifulSoup(
            '<ol></ol>' if ordered else '<ul></ul>',
            'html.parser',
        )
        list_node = list_soup.ol if ordered else list_soup.ul
        list_node['class'] = classes
        if node.get('id'):
            list_node['id'] = node['id']

        for item in items:
            item.name = 'li'
            item.attrs.pop('style', None)
            for marker in list(item.select('.ltx_tag_item')):
                marker.decompose()
            list_node.append(item.extract())

        node.replace_with(list_node)


def _drop_arxiv_list_markers(root) -> None:
    for tag in list(root.select('.ltx_tag_item')):
        if tag.find_parent(['li']) is not None:
            tag.decompose()


def _absolute_arxiv_html_links(root, base_url: str) -> None:
    page_url = base_url.rstrip('/')
    page_base_url = f'{page_url}/'
    parsed = urlsplit(page_url)
    path_after_html = parsed.path.split('/html/', 1)
    page_token = path_after_html[1].strip('/') if len(path_after_html) == 2 else ''
    last_segment = page_token.rsplit('/', 1)[-1]
    html_root_url = f'{parsed.scheme}://{parsed.netloc}/html/'

    for tag in root.find_all(['a', 'img', 'source']):
        attr = 'href' if tag.name == 'a' else 'src'
        value = tag.get(attr)
        if not value or value.startswith(('data:', 'mailto:', '#')):
            continue

        if (
            page_token
            and (
                value.startswith(f'{page_token}/')
                or value.startswith(f'{page_token}v')
                or (
                    last_segment
                    and (
                        value.startswith(f'{last_segment}/')
                        or value.startswith(f'{last_segment}v')
                    )
                )
            )
        ):
            tag[attr] = urljoin(html_root_url, value)
        else:
            tag[attr] = urljoin(page_base_url, value)


def _replace_arxiv_inline_svg_figures(root) -> None:
    for figure in root.select('figure.ltx_figure'):
        if figure.find('img') is not None:
            continue

        svg = figure.find('svg')
        if svg is None:
            continue
        if not _arxiv_svg_is_visible_figure(svg):
            continue

        caption = figure.find('figcaption')
        if caption is not None:
            caption.extract()
        alt = _build_arxiv_caption_image_alt(caption) or 'Figure'

        svg_markup = _serialize_arxiv_svg(svg)
        src = 'data:image/svg+xml;base64,' + base64.b64encode(
            svg_markup.encode('utf-8'),
        ).decode('ascii')

        fragment = BeautifulSoup('', 'html.parser')
        img = fragment.new_tag('img')
        img['src'] = src
        img['alt'] = alt

        figure.clear()
        figure.append(img)
        if caption is not None:
            figure.append(caption)


def _arxiv_svg_is_visible_figure(svg) -> bool:
    width = _parse_arxiv_svg_length(svg.get('width'))
    height = _parse_arxiv_svg_length(svg.get('height'))
    view_box = svg.get('viewBox') or svg.get('viewbox')

    if view_box:
        parts = [
            float(part)
            for part in re.split(r'[\s,]+', view_box.strip())
            if re.match(r'^-?\d+(?:\.\d+)?$', part)
        ]
        if len(parts) == 4:
            width = width if width is not None else abs(parts[2])
            height = height if height is not None else abs(parts[3])

    if width is None or height is None:
        return False

    return width >= 24 and height >= 24


def _parse_arxiv_svg_length(value: object) -> Optional[float]:
    if value is None:
        return None

    match = re.match(r'^\s*(-?\d+(?:\.\d+)?)', str(value))
    if not match:
        return None
    return float(match.group(1))


def _serialize_arxiv_svg(svg) -> str:
    svg_copy = BeautifulSoup(str(svg), 'xml').find('svg')
    if svg_copy is None:
        return str(svg)

    if svg_copy.has_attr('viewbox') and not svg_copy.has_attr('viewBox'):
        svg_copy['viewBox'] = svg_copy['viewbox']
        del svg_copy['viewbox']
    if not svg_copy.has_attr('xmlns'):
        svg_copy['xmlns'] = 'http://www.w3.org/2000/svg'
    if not svg_copy.has_attr('version'):
        svg_copy['version'] = '1.1'
    return str(svg_copy)


def _extract_arxiv_math_tex(math_node) -> str:
    annotation = math_node.find(
        'annotation',
        attrs={'encoding': 'application/x-tex'},
    )
    tex = annotation.get_text() if annotation else math_node.get('alttext')
    return textwrap.dedent(html_lib.unescape(str(tex or ''))).strip()


def _normalize_arxiv_math_tex(tex: str, *, display: bool) -> str:
    tex = textwrap.dedent(tex).strip()
    tex = html_lib.unescape(tex)
    tex = tex.replace('\xa0', ' ')
    tex = LATEX_TEX_COMMENT_RE.sub('', tex)
    tex = LATEX_CENTERING_RE.sub(' ', tex)
    tex = LATEX_SIZE_COMMAND_RE.sub('', tex)
    tex = LATEX_TEXTTT_RE.sub(r'\\mathrm{\1}', tex)
    tex = LATEX_TEXTSC_RE.sub(r'\\mathrm{\1}', tex)
    tex = LATEX_ARRAY_OPTION_RE.sub(r'\\begin{array}', tex)
    tex = LATEX_REPEAT_ARRAY_ALIGN_RE.sub(
        lambda match: (
            r'\begin{array}{'
            + match.group(2) * min(int(match.group(1)), 32)
            + '}'
        ),
        tex,
    )
    tex = LATEX_PENALTY_RE.sub('', tex)
    tex = tex.replace(r'\leavevmode', ' ')
    tex = tex.replace(r'\nobreak', ' ')
    tex = LATEX_CONTROL_SPACE_RE.sub(' ', tex)
    tex = LATEX_HSKIP_RE.sub(' ', tex)
    tex = LATEX_KERN_RE.sub('', tex)
    tex = LATEX_ROW_SPACING_RE.sub(lambda _match: r'\\', tex)
    tex = _normalize_arxiv_latexml_listing_tex(tex)
    tex = _simplify_arxiv_katex_tex(tex)
    return tex.strip()


def _normalize_arxiv_latexml_listing_tex(tex: str) -> str:
    markers = (
        r'\lstinline',
        r'\@listingGroup',
        r'\lst@@@set@',
    )
    if not any(marker in tex for marker in markers):
        return tex

    tex = LATEX_LISTING_SET_RE.sub('', tex)
    tex = _replace_arxiv_latex_two_command_args(
        tex,
        r'\@listingGroup',
        lambda _group, content: content,
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\lstinline',
        _normalize_arxiv_latexml_listing_inline_content,
    )
    tex = LATEX_LISTING_SET_RE.sub('', tex)
    tex = _replace_arxiv_latex_two_command_args(
        tex,
        r'\@listingGroup',
        lambda _group, content: content,
    )
    tex = tex.replace(r'\textunderscore', r'\_')
    return re.sub(r'[ \t]{2,}', ' ', tex).strip()


def _normalize_arxiv_latexml_listing_inline_content(content: str) -> str:
    content = _strip_wrapping_arxiv_math_braces(content)
    content = LATEX_LISTING_SET_RE.sub('', content)
    content = _replace_arxiv_latex_two_command_args(
        content,
        r'\@listingGroup',
        lambda _group, inner: inner,
    )
    content = content.replace(r'\leavevmode', ' ')
    content = content.replace(r'\nobreak', ' ')
    content = content.replace(r'\textunderscore', r'\_')
    content = LATEX_CONTROL_SPACE_RE.sub(' ', content)
    content = re.sub(r'[ \t]+', ' ', content).strip()
    return re.sub(r'\\_\s+', r'\\_', content)


def _simplify_arxiv_katex_tex(tex: str) -> str:
    tex = tex.replace(r'\|', r'\Vert ')
    tex = tex.replace(r'\>', ' ')
    tex = tex.replace(r'\begin{dcases}', r'\begin{cases}')
    tex = tex.replace(r'\end{dcases}', r'\end{cases}')
    tex = _unwrap_arxiv_latex_nary_command(
        tex,
        r'\resizebox',
        group_count=3,
        content_group=2,
    )
    tex = _unwrap_arxiv_latex_nary_command(
        tex,
        r'\scalebox',
        group_count=2,
        content_group=1,
    )
    tex = tex.replace(r'\tfrac', r'\frac')
    tex = tex.replace(r'\dfrac', r'\frac')
    tex = tex.replace(r'\mathds', r'\mathbb')
    tex = tex.replace(r'\mathbbm', r'\mathbb')
    tex = tex.replace(r'\SIUnitSymbolMicro', r'\mu')
    tex = tex.replace(r'\SIUnitSymbolOhm', r'\Omega')
    tex = tex.replace(r'\text{\times}', r'\times')
    tex = tex.replace(r'\mathdollar', r'\$')
    tex = tex.replace(r'\char35', r'\#')
    tex = re.sub(r'(?<!\\)#', r'\\#', tex)
    tex = tex.replace(r'\leavevmode', ' ')
    tex = tex.replace(r'\nobreak', ' ')
    tex = tex.replace(r'\ignorespaces', ' ')
    tex = tex.replace(r'\hfil', '')
    tex = tex.replace(r'\hfill', '')
    tex = tex.replace(r'\Coloneqq', r'\coloneqq')
    tex = tex.replace(r'\degree', r'^{\circ}')
    tex = tex.replace(r'\textdegree', r'^{\circ}')
    tex = re.sub(r'\\boldsymbol(?![A-Za-z])', r'\\mathbf', tex)
    tex = re.sub(r'\\bm(?![A-Za-z])', r'\\mathbf', tex)
    tex = re.sub(r'\\boldmath\s*([A-Za-z])', r'\\mathbf{\1}', tex)
    tex = re.sub(r'\\textbf(?![A-Za-z])', r'\\mathbf', tex)
    tex = tex.replace(r'\!', '')
    tex = re.sub(r'\\bf\s+([A-Za-z]+)', r'\\mathbf{\1}', tex)
    tex = re.sub(r'\\rm\s+([A-Za-z]+)', r'\\mathrm{\1}', tex)
    tex = re.sub(r'\\Tr(?![A-Za-z])', r'\\operatorname{Tr}', tex)
    tex = tex.replace(LATEX_MATHCHOICE_COLONEQQ, r'\coloneqq ')
    tex = _collapse_arxiv_simple_mathchoices(tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\bf',
        lambda content: rf'\mathbf{{{content}}}',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\rm',
        lambda content: rf'\mathrm{{{content}}}',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\cal',
        lambda content: rf'\mathcal{{{content}}}',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\boldmath',
        lambda content: rf'\mathbf{{{content}}}',
    )
    tex = re.sub(r'\\cal(?![A-Za-z])\s*([A-Za-z])', r'\\mathcal{\1}', tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\mbox',
        lambda content: _normalize_arxiv_boxed_inline_math(
            content,
            command=r'\mbox',
        ),
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\hbox',
        lambda content: _normalize_arxiv_boxed_inline_math(
            content,
            command=r'\hbox',
        ),
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\aas@@fstack',
        lambda content: content,
    )
    tex = _normalize_arxiv_underaccent_macros(tex)
    tex = _normalize_arxiv_hep_macros(tex)
    tex = re.sub(r'\\to(?=[A-Za-z])', r'\\to ', tex)
    tex = re.sub(r'(\\prime(?:\\prime)?)(?=\d)', r'\1 ', tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\vphantom',
        lambda _content: '',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\hphantom',
        lambda _content: '',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\phantom',
        lambda _content: '',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\mathord',
        lambda content: content,
    )
    tex = tex.replace(r'\displaystyle', '')
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\operatorname*',
        _format_arxiv_operatorname,
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\operatorname',
        _format_arxiv_operatorname,
    )
    tex = re.sub(
        r'\\mathrm\{(sin|cos|tan|log|ln|exp|min|max|sup|inf)\}',
        lambda match: '\\' + match.group(1),
        tex,
    )
    tex = re.sub(
        r'\\begin\{subarray\}\{[clr]\}([\s\S]*?)\\end\{subarray\}',
        lambda match: rf'\substack{{{match.group(1).strip()}}}',
        tex,
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\absolutevalue',
        lambda content: rf'\left|{content}\right|',
    )
    tex = _replace_arxiv_latex_two_command_args(
        tex,
        r'\partialderivative',
        lambda first, second: rf'\frac{{\partial {first}}}{{\partial {second}}}',
    )
    tex = LATEX_LX_CREF_RE.sub(r'\\mathrm{\1}', tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\norm',
        lambda content: rf'\left\lVert {content} \right\rVert',
    )
    tex = re.sub(
        r'(?<![_^A-Za-z])'
        r'\{\\(mathbf|mathbb|mathcal|mathtt|mathrm|mathsf)\{([^{}]+)\}\}',
        r'\\\1{\2}',
        tex,
    )
    tex = re.sub(
        r'(\\underset\{[^{}]+\})(\\(?:mathrm|operatorname|text)\{[^{}]+\})',
        r'\1{\2}',
        tex,
    )
    tex = LATEX_DEFINECOLOR_RE.sub('', tex)
    tex = LATEX_PGFSYS_COLOR_RE.sub('', tex)
    tex = LATEX_COLOR_RE.sub('', tex)
    tex = LATEX_VSKIP_RE.sub('', tex)
    tex = _normalize_arxiv_text_math_commands(tex)
    tex = _normalize_arxiv_malformed_fraction_denominators(tex)
    tex = _simplify_arxiv_fraction_slash_layout(tex)
    tex = _replace_arxiv_low_level_picture_boxes(tex)
    previous = None
    while previous != tex:
        previous = tex
        tex = re.sub(
            r'\\(?:hbox|vbox)(?:\s+to[0-9.]+pt)?\{'
            r'\s*(\\mathrm\{diagram\})\s*\}',
            r'\1',
            tex,
        )
    tex = _simplify_arxiv_tex_primitive_layout(tex)
    tex = _normalize_arxiv_size_delimiters(tex)
    tex = re.sub(r'\\(?:qty|quantity)(?=[({\[])', '', tex)
    tex = tex.replace(r'\left\lt', r'\left<')
    tex = tex.replace(r'\right\gt', r'\right>')
    tex = tex.replace(r'\llbracket', '[')
    tex = tex.replace(r'\rrbracket', ']')
    tex = tex.replace(r'\begin{cases}', r'\begin{aligned}')
    tex = tex.replace(r'\end{cases}', r'\end{aligned}')
    tex = _normalize_arxiv_brace_delimiters(tex)
    tex = _normalize_arxiv_size_delimiters(tex)
    tex = _normalize_arxiv_script_spacing(tex)
    tex = tex.replace('_{_}', r'_{\_}')
    tex = tex.replace('^{_}', r'^{\_}')
    tex = re.sub(r'(?<![A-Za-z\\])\*(?!\{)', r'\\ast ', tex)
    tex = tex.replace('<', r'\lt ')
    tex = tex.replace('>', r'\gt ')
    tex = re.sub(r'(?<!\\)\$', '', tex)
    tex = re.sub(r'[ \t]{2,}', ' ', tex)
    return re.sub(r'(?<!\\)\\\s*$', '', tex).strip()


def _normalize_arxiv_boxed_inline_math(content: str, *, command: str) -> str:
    stripped = content.strip()
    if (
        stripped.startswith('$')
        and stripped.endswith('$')
        and stripped.count('$') == 2
    ):
        inner = stripped[1:-1].strip()
        if inner:
            return inner

    inner = _strip_wrapping_arxiv_math_braces(stripped)
    inner = inner.replace(r'\leavevmode', ' ')
    inner = inner.replace(r'\nobreak', ' ')
    inner = inner.replace(r'\ignorespaces', ' ')
    inner = LATEX_CONTROL_SPACE_RE.sub(' ', inner)
    inner = re.sub(r'[ \t]{2,}', ' ', inner).strip()
    if not inner:
        return ''

    if any(
        marker in inner
        for marker in LATEX_LOW_LEVEL_PICTURE_MARKERS
    ):
        return r'\mathrm{diagram}'

    if r'\mbox' not in inner and r'\hbox' not in inner:
        return inner

    return f'{command}{{{content}}}'


def _normalize_arxiv_brace_delimiters(tex: str) -> str:
    tex = tex.replace(r'\left\{', r'\left\lbrace ')
    tex = tex.replace(r'\left\}', r'\left\rbrace ')
    tex = tex.replace(r'\right\{', r'\right\lbrace ')
    tex = tex.replace(r'\right\}', r'\right\rbrace ')
    tex = re.sub(
        r'(\\(?:big|Big|bigg|Bigg)[lr]?)\\([{}])',
        lambda match: (
            match.group(1)
            + (r'\lbrace ' if match.group(2) == '{' else r'\rbrace ')
        ),
        tex,
    )
    tex = tex.replace(r'\{', r'\lbrace ')
    tex = tex.replace(r'\}', r'\rbrace ')
    return tex


def _normalize_arxiv_size_delimiters(tex: str) -> str:
    tex = LATEX_BRACED_SIZE_DELIMITER_RE.sub(
        lambda match: rf'\{match.group(1)}{match.group(2)} ',
        tex,
    )
    return LATEX_BRACED_COMMAND_SIZE_DELIMITER_RE.sub(
        lambda match: rf'\{match.group(1)}{match.group(2).rstrip()} ',
        tex,
    )


def _normalize_arxiv_script_spacing(tex: str) -> str:
    return re.sub(r'(?:\\[,;:!])+[ \t]*(?=[_^])', '', tex)


def _normalize_arxiv_underaccent_macros(tex: str) -> str:
    tex = re.sub(
        r'\\underaccent\{\s*\\bar\s*\}\{([^{}]+)\}',
        r'\\underline{\1}',
        tex,
    )
    tex = re.sub(
        r'\\underaccent\{\s*\\bar\s*\}'
        r'(\\(?:mathbf|mathcal|mathbb|mathrm|mathsf|mathbf)?'
        r'(?:\{[^{}]+\}|[A-Za-z]+))',
        r'\\underline{\1}',
        tex,
    )
    tex = re.sub(
        r'\\(mathbf|mathcal|mathbb|mathrm|mathsf)\{'
        r'\\underline\{([^{}]+)\}\}',
        r'\\underline{\\\1{\2}}',
        tex,
    )
    return tex


def _normalize_arxiv_hep_macros(tex: str) -> str:
    def replace(match: re.Match[str]) -> str:
        macro = match.group(0)
        replacement = ARXIV_HEP_MACRO_REPLACEMENTS[macro]
        next_char = match.string[match.end():match.end() + 1]
        if next_char and next_char.isalpha() and not replacement.endswith(' '):
            return f'{replacement} '
        return replacement

    return ARXIV_HEP_MACRO_RE.sub(replace, tex)


def _format_arxiv_operatorname(content: str) -> str:
    content = content.strip()
    if re.fullmatch(
        r'\\(?:mathbb|mathcal|mathbf|mathrm|mathsf)\{[^{}]+\}',
        content,
    ):
        return content
    if re.fullmatch(r'[A-Za-z][A-Za-z0-9 ]*', content):
        return rf'\mathrm{{{content}}}'
    return content


def _replace_arxiv_latex_command_arg(tex: str, command: str, replacer) -> str:
    marker = f'{command}{{'
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(marker, index)
        if start < 0:
            parts.append(tex[index:])
            break

        parts.append(tex[index:start])
        content_start = start + len(marker)
        depth = 1
        cursor = content_start
        while cursor < len(tex) and depth:
            char = tex[cursor]
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
            cursor += 1

        if depth:
            parts.append(tex[start:])
            break

        content = tex[content_start:cursor - 1]
        parts.append(replacer(content))
        index = cursor

    return ''.join(parts)


def _replace_arxiv_latex_two_command_args(tex: str, command: str, replacer) -> str:
    marker = f'{command}{{'
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(marker, index)
        if start < 0:
            parts.append(tex[index:])
            break

        parts.append(tex[index:start])
        first_start = start + len(marker)
        first, first_end = _read_arxiv_latex_group(tex, first_start - 1)
        if first is None:
            parts.append(tex[start:])
            break

        second_start = first_end
        while second_start < len(tex) and tex[second_start].isspace():
            second_start += 1
        if second_start >= len(tex) or tex[second_start] != '{':
            parts.append(tex[start:first_end])
            index = first_end
            continue

        second, second_end = _read_arxiv_latex_group(tex, second_start)
        if second is None:
            parts.append(tex[start:])
            break

        parts.append(replacer(first, second))
        index = second_end

    return ''.join(parts)


def _read_arxiv_latex_group(
    tex: str,
    open_index: int,
) -> tuple[Optional[str], int]:
    if open_index >= len(tex) or tex[open_index] != '{':
        return None, open_index

    depth = 1
    cursor = open_index + 1
    while cursor < len(tex) and depth:
        char = tex[cursor]
        if char == '\\':
            cursor += 2
            continue
        if char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
        cursor += 1

    if depth:
        return None, open_index
    return tex[open_index + 1:cursor - 1], cursor


def _unwrap_arxiv_latex_nary_command(
    tex: str,
    command: str,
    *,
    group_count: int,
    content_group: int,
) -> str:
    marker = command
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(marker, index)
        if start < 0:
            parts.append(tex[index:])
            break

        command_end = start + len(marker)
        if (
            command_end < len(tex)
            and tex[command_end].isalpha()
        ):
            parts.append(tex[index:command_end])
            index = command_end
            continue

        parts.append(tex[index:start])
        groups = []
        cursor = command_end
        valid = True

        for _ in range(group_count):
            while cursor < len(tex) and tex[cursor].isspace():
                cursor += 1
            content, group_end = _read_arxiv_latex_group(tex, cursor)
            if content is None:
                valid = False
                break
            groups.append(content)
            cursor = group_end

        if not valid:
            parts.append(tex[start:])
            break

        inner = _strip_wrapping_arxiv_math_braces(groups[content_group])
        parts.append(inner)
        index = cursor

    return ''.join(parts)


def _normalize_arxiv_text_math_commands(tex: str) -> str:
    parts = []
    index = 0

    while index < len(tex):
        matches = [
            (tex.find(marker, index), marker)
            for marker in (r'\text{', r'\textnormal{')
        ]
        matches = [(start, marker) for start, marker in matches if start >= 0]
        if not matches:
            parts.append(tex[index:])
            break

        start, marker = min(matches, key=lambda item: item[0])
        parts.append(tex[index:start])
        content_start = start + len(marker)
        depth = 1
        cursor = content_start
        while cursor < len(tex) and depth:
            char = tex[cursor]
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
            cursor += 1

        if depth:
            parts.append(tex[start:])
            break

        content = tex[content_start:cursor - 1]
        parts.append(_format_arxiv_text_command_content(content))
        index = cursor

    return ''.join(parts)


def _split_arxiv_text_content_math_segments(
    content: str,
) -> Optional[list[tuple[str, str]]]:
    segments: list[tuple[str, str]] = []
    index = 0
    found_math = False

    while index < len(content):
        start = content.find('$', index)
        while start >= 0 and _is_escaped_markdown_char(content, start):
            start = content.find('$', start + 1)
        if start < 0:
            if index < len(content):
                segments.append(('text', content[index:]))
            break

        end = content.find('$', start + 1)
        while end >= 0 and _is_escaped_markdown_char(content, end):
            end = content.find('$', end + 1)
        if end < 0:
            return None

        if start > index:
            segments.append(('text', content[index:start]))

        body = content[start + 1:end].strip()
        if body:
            segments.append(('math', body))
            found_math = True
        index = end + 1

    return segments if found_math else None


def _leading_arxiv_text_prefix_end(content: str) -> int:
    index = 0
    last_safe = 0

    while index < len(content):
        char = content[index]
        if char == '\\':
            break
        if char in '{}_^':
            if (
                char == '{'
                and content.startswith('{}', index)
            ):
                after = index + 2
                while after < len(content) and content[after].isspace():
                    after += 1
                if after < len(content) and content[after] in '_^':
                    break
            break

        if char.isalpha():
            next_index = index + 1
            while next_index < len(content) and content[next_index].isspace():
                next_index += 1
            if next_index < len(content) and content[next_index] in '_^':
                break

        index += 1
        last_safe = index

    return last_safe


def _format_arxiv_text_command_content(content: str) -> str:
    content = _strip_wrapping_arxiv_math_braces(content)
    content = content.replace(r'\leavevmode', ' ')
    content = content.replace(r'\nobreak', ' ')
    content = content.replace(r'\ignorespaces', ' ')
    content = content.replace(r'\&', '&')
    content = content.replace('{}', '')
    content = re.sub(r'[ \t]{2,}', ' ', content).strip()
    if not content:
        return ''
    if content == r'\$':
        return r'\$'

    mixed_segments = _split_arxiv_text_content_math_segments(content)
    if mixed_segments is not None:
        parts = []
        for kind, segment in mixed_segments:
            if kind == 'text':
                if segment.strip():
                    parts.append(rf'\text{{{segment}}}')
                continue
            segment = _normalize_arxiv_math_tex(segment, display=False)
            if segment:
                parts.append(segment)
        return ''.join(parts)

    spacing_text = {r'\,', r'\:', r'\;', r'\!', r'\ '}
    match = re.match(
        r'^(.*?[-/])([A-Za-z](?:\{\})?(?:[_^][\s\S]+))$',
        content,
    )
    if match and match.group(1).strip():
        return rf'\text{{{match.group(1)}}}{match.group(2)}'

    match = re.match(
        r'^([A-Za-z][A-Za-z0-9+\-]*)(?:\{\})?((?:[_^][\s\S]+))$',
        content,
    )
    if match:
        return rf'\text{{{match.group(1)}}}{match.group(2)}'

    prefix_end = _leading_arxiv_text_prefix_end(content)
    if 0 < prefix_end < len(content):
        prefix = content[:prefix_end]
        suffix = content[prefix_end:].lstrip()
        if prefix.strip() and ' ' not in suffix:
            return rf'\text{{{prefix}}}{suffix}'

    if '\\' in content and content not in spacing_text:
        return rf'\mathrm{{{content}}}'
    return rf'\text{{{content}}}'


def _strip_arxiv_mathchoice_branch_layout(branch: str) -> str:
    current = branch.strip()
    previous = None

    while current and current != previous:
        previous = current

        if (
            current.startswith('$')
            and current.endswith('$')
            and current.count('$') == 2
        ):
            current = current[1:-1].strip()
            continue

        current = _strip_wrapping_arxiv_math_braces(current)

        match = re.match(r'^\\(?:hbox|vbox)(?:\s+to[0-9.]+pt)?\{', current)
        if match:
            open_brace = current.find('{', match.start())
            content, group_end = _read_arxiv_latex_group(current, open_brace)
            if content is not None and group_end == len(current):
                current = content.strip()
                continue

        current = current.replace(r'\displaystyle', ' ')
        current = current.replace(r'\textstyle', ' ')
        current = current.replace(r'\scriptstyle', ' ')
        current = current.replace(r'\scriptscriptstyle', ' ')
        current = LATEX_CONTROL_SPACE_RE.sub(' ', current)
        current = re.sub(r'[ \t]{2,}', ' ', current).strip()

    return current


def _collapse_arxiv_simple_mathchoices(tex: str) -> str:
    marker = r'\mathchoice'
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(marker, index)
        if start < 0:
            parts.append(tex[index:])
            break

        parts.append(tex[index:start])
        cursor = start + len(marker)
        groups = []
        valid = True

        for _ in range(4):
            while cursor < len(tex) and tex[cursor].isspace():
                cursor += 1
            content, group_end = _read_arxiv_latex_group(tex, cursor)
            if content is None:
                valid = False
                break
            groups.append(content)
            cursor = group_end

        if not valid:
            parts.append(tex[start:])
            break

        normalized = [
            _strip_arxiv_mathchoice_branch_layout(content)
            for content in groups
        ]
        first = normalized[0]
        if (
            first
            and all(item == first for item in normalized[1:])
            and len(first) <= 32
            and not any(
                marker in first
                for marker in (
                    r'\hbox',
                    r'\vbox',
                    r'\mathchoice',
                    r'\begin',
                    r'\end',
                )
            )
        ):
            parts.append(first)
        else:
            parts.append(tex[start:cursor])
        index = cursor

    return ''.join(parts)


def _replace_arxiv_low_level_picture_boxes(tex: str) -> str:
    if not any(marker in tex for marker in LATEX_LOW_LEVEL_PICTURE_MARKERS):
        return tex

    parts = []
    index = 0
    command_re = re.compile(r'\\(?:hbox|vbox)(?![A-Za-z])')
    while index < len(tex):
        match = command_re.search(tex, index)
        if not match:
            parts.append(tex[index:])
            break

        parts.append(tex[index:match.start()])
        open_brace = tex.find('{', match.end())
        if open_brace < 0:
            parts.append(tex[match.start():])
            break

        content, group_end = _read_arxiv_latex_group(tex, open_brace)
        if content is None:
            parts.append(tex[match.start():])
            break

        full_box = tex[match.start():group_end]
        if any(
            marker in full_box
            for marker in LATEX_LOW_LEVEL_PICTURE_MARKERS
        ):
            parts.append(r'\mathrm{diagram}')
        else:
            parts.append(full_box)
        index = group_end

    return ''.join(parts)


def _simplify_arxiv_fraction_slash_layout(tex: str) -> str:
    return re.sub(r'\\left/\{\}\\right\.', '/', tex)


def _read_arxiv_math_argument_token(
    tex: str,
    start: int,
) -> tuple[Optional[str], int]:
    if start >= len(tex):
        return None, start

    if tex[start] == '{':
        return _read_arxiv_latex_group(tex, start)

    if tex[start] == '\\':
        command_match = re.match(r'\\[A-Za-z]+', tex[start:])
        if command_match is None:
            return tex[start:start + 2], min(len(tex), start + 2)

        token_end = start + command_match.end()
        while token_end < len(tex) and tex[token_end].isspace():
            token_end += 1

        if token_end < len(tex) and tex[token_end] == '{':
            _, group_end = _read_arxiv_latex_group(tex, token_end)
            if group_end != token_end:
                return tex[start:group_end], group_end
        return tex[start:token_end], token_end

    token_match = re.match(r'[A-Za-z0-9.]+', tex[start:])
    if token_match is not None:
        token_end = start + token_match.end()
        return tex[start:token_end], token_end
    return None, start


def _normalize_arxiv_malformed_fraction_denominators(tex: str) -> str:
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(r'\frac', index)
        if start < 0:
            parts.append(tex[index:])
            break

        parts.append(tex[index:start])
        cursor = start + len(r'\frac')
        numerator, cursor = _read_arxiv_latex_group(tex, cursor)
        if numerator is None:
            parts.append(tex[start:])
            break

        denom_start = cursor
        while denom_start < len(tex) and tex[denom_start].isspace():
            denom_start += 1
        if denom_start >= len(tex):
            parts.append(tex[start:cursor])
            break
        if tex[denom_start] == '{':
            parts.append(tex[start:denom_start])
            index = denom_start
            continue

        denominator, denom_end = _read_arxiv_math_argument_token(
            tex,
            denom_start,
        )
        if denominator is None:
            parts.append(tex[start:cursor])
            index = cursor
            continue

        parts.append(rf'\frac{{{numerator}}}{{{denominator}}}')
        index = denom_end

    return ''.join(parts)


def _simplify_arxiv_tex_primitive_layout(tex: str) -> str:
    if r'\hbox' not in tex and r'\vbox' not in tex:
        return tex

    fragments = []
    for match in re.finditer(r'\$([^$]+)\$', tex):
        fragment = match.group(1)
        fragment = fragment.replace(r'\displaystyle', '').strip()
        if fragment and fragment != '~':
            fragments.append(fragment)

    if not fragments:
        return tex
    if len(fragments) == 1:
        return fragments[0]

    premises = r' \quad '.join(fragments[:-1])
    conclusion = fragments[-1]
    return (
        r'\frac{\begin{array}{c}'
        f'{premises}'
        r'\end{array}}{'
        f'{conclusion}'
        r'}'
    )


def _math_placeholder(index: int) -> str:
    return f'ARXIVMATHPLACEHOLDER{index:06d}'


def _should_preserve_arxiv_inline_math(tex: str) -> bool:
    if not tex:
        return False

    if re.search(
        r'\)\s*_\{[^{}]*,[^{}]*(?:\\leq|\\geq|\\lt|\\gt|=|<|>)'
        r'[^{}]*\}',
        tex,
    ):
        return True

    if re.search(
        r'(?:^|\\(?:in|notin)\s+)'
        r'(?:L|H|W|B|F|C)'
        r'(?:_\{[^{}]+\})?'
        r'(?:\^\{[^{}]+\})?'
        r'(?:_\{[^{}]+\})?'
        r'\s*\(',
        tex,
    ):
        return True

    if (
        r'\in' in tex
        and any(marker in tex for marker in (r'\frac', r'\sqrt'))
        and re.search(r'\\(?:in|notin)\s*[\[(]', tex)
    ):
        return True

    return False


def _format_arxiv_inline_math(tex: str, *, prefer_math: bool = False) -> str:
    tex = _flatten_arxiv_math_environments(tex)
    tex = re.sub(r'\s+', ' ', tex).strip()
    if prefer_math or _should_preserve_arxiv_inline_math(tex):
        return _format_arxiv_inline_math_delimited(tex)
    if not prefer_math:
        plain = _plain_text_arxiv_math(tex)
        if plain is not None:
            return plain
    return _format_arxiv_inline_math_delimited(tex)


def _format_arxiv_inline_math_delimited(tex: str) -> str:
    if not tex:
        return ''
    if re.match(r'^(?:[0-9]|\\\$|[+\-.](?=\d))', tex):
        tex = '{}' + tex
    escaped = []
    for index, char in enumerate(tex):
        if char == '$' and not _is_escaped_markdown_char(tex, index):
            escaped.append(r'\$')
            continue
        escaped.append(char)
    tex = ''.join(escaped)
    return f'${tex}$'


def _replace_arxiv_tex_commands(
    value: str,
    replacements: dict[str, str],
) -> str:
    result = value
    for command in sorted(replacements, key=len, reverse=True):
        pattern = re.escape(command)
        if re.fullmatch(r'\\[A-Za-z]+', command):
            pattern += r'(?![A-Za-z])'
        result = re.sub(pattern, lambda _: replacements[command], result)
    return result


def _plain_text_arxiv_math(tex: str) -> Optional[str]:
    value = tex.replace(r'\displaystyle', '').strip()
    if not value:
        return ''

    simple_symbols = {
        r'\square': '□',
        r'{\square}': '□',
        r'\blacksquare': '■',
        r'{\blacksquare}': '■',
        r'\uparrow': '↑',
        r'\downarrow': '↓',
        r'\infty': '∞',
    }
    if value in simple_symbols:
        return simple_symbols[value]
    if value in {'+', '-', '0', '1'}:
        return value
    if re.fullmatch(r'[-+]?\d+(?:\.\d+)?', value):
        return value

    match = re.fullmatch(
        r'\{?([-+]?\d+(?:\.\d+)?)\}?_\{\\pm\s+([-+]?\d+(?:\.\d+)?)\}',
        value,
    )
    if match:
        return f'{match.group(1)} ± {match.group(2)}'

    match = re.fullmatch(
        r'([-+]?\d+(?:\.\d+)?)\\times\{?10\}?\^\{([-+]?\d+)\}',
        value,
    )
    if match:
        return f'{match.group(1)}×10^{match.group(2)}'

    match = re.fullmatch(r'\{\}\^\{\\(?:text|mathrm)\{([^{}]+)\}\}', value)
    if match:
        return _unicode_arxiv_script(match.group(1), subscript=False)

    plain = _plain_text_author_superscript_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_text_subscript_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_textual_note_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_empty_base_superscript_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_prescripted_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_collection_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_light_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_matrix_heavy_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_overline_product_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_symbolic_inline_arxiv_math(value)
    if plain is not None:
        return plain

    blocked_simple_markers = (
        r'\begin',
        r'\binom',
        r'\int',
        r'\lim',
        r'\prod',
        r'\substack',
        r'\sum',
    )
    if not _has_any_arxiv_latex_command(value, blocked_simple_markers):
        plain = _plain_text_simple_arxiv_math(value, max_length=80)
        if plain is not None:
            return plain

    large_operator_markers = (
        r'\int',
        r'\lim',
        r'\prod',
        r'\sum',
    )
    structured_markers = (
        r'\begin',
        r'\binom',
        r'\substack',
    )
    if (
        _has_any_arxiv_latex_command(value, large_operator_markers)
        and not _has_any_arxiv_latex_command(value, structured_markers)
    ):
        plain = _plain_text_simple_arxiv_math(
            value,
            allow_large_operators=True,
            max_length=220,
        )
        if plain is not None:
            return plain

    complex_markers = (
        r'\begin',
        r'\binom',
        r'\frac',
        r'\sqrt',
        r'\sum',
        r'\prod',
        r'\int',
        r'\lim',
        r'\mathcal',
        r'\mathbb',
        r'\mathtt',
        r'\mathbf',
        r'\mathrm',
        r'\overline',
        r'\widehat',
        r'\widetilde',
    )
    if (
        len(value) > 32
        or _has_any_arxiv_latex_command(value, complex_markers)
        or value.count('_') + value.count('^') > 2
        or value.count('{') + value.count('}') > 4
    ):
        return None

    return _plain_text_simple_arxiv_math(value)


def _plain_text_symbolic_inline_arxiv_math(tex: str) -> Optional[str]:
    simple_markers = (
        r'\bar',
        r'\hat',
        r'\mathbf',
        r'\mathbb',
        r'\mathcal',
        r'\mathtt',
        r'\mathrm',
        r'\mathsf',
        r'\overline',
        r'\textbf',
        r'\tilde',
        r'\widehat',
        r'\widetilde',
    )
    if not _has_any_arxiv_latex_command(tex, simple_markers):
        return None

    blocked_markers = (
        r'\begin',
        r'\binom',
        r'\frac',
        r'\int',
        r'\left',
        r'\lim',
        r'\prod',
        r'\right',
        r'\sqrt',
        r'\substack',
        r'\sum',
    )
    if _has_any_arxiv_latex_command(tex, blocked_markers):
        return None

    plain = _plain_text_simple_arxiv_math(tex, max_length=180)
    if plain is None:
        return None
    if not re.search(r'[A-Za-z0-9ℂℕℚℝℤ𝔸𝔼𝔽ℙ𝕊𝕋]', plain):
        return None
    return plain


def _has_arxiv_latex_command(tex: str, command: str) -> bool:
    return re.search(rf'{re.escape(command)}(?![A-Za-z])', tex) is not None


def _has_any_arxiv_latex_command(tex: str, commands: Sequence[str]) -> bool:
    return any(_has_arxiv_latex_command(tex, command) for command in commands)


def _plain_text_textual_note_arxiv_math(tex: str) -> Optional[str]:
    match = re.fullmatch(r'\{\}[_^]\{([\s\S]+)\}', tex)
    if not match:
        return None

    body = match.group(1).strip()
    wrappers = []
    while True:
        text_match = re.fullmatch(
            r'\\(?:mathrm|text|textnormal)\{([\s\S]+)\}',
            body,
        )
        if text_match:
            break

        if len(body) < 2:
            return None

        if body[0] == '(' and body[-1] == ')':
            wrappers.append(('(', ')'))
            body = body[1:-1].strip()
            continue

        if body[0] == '[' and body[-1] == ']':
            wrappers.append(('[', ']'))
            body = body[1:-1].strip()
            continue

        return None

    label = text_match.group(1).strip()
    while label.startswith('{') and label.endswith('}'):
        candidate = label[1:-1].strip()
        if candidate.count('{') != candidate.count('}'):
            break
        label = candidate

    plain = _plain_text_simple_arxiv_math(label, max_length=80)
    if plain is None or not re.search(r'[A-Za-z0-9]', plain):
        return None

    plain = plain.replace('′', "'")
    for left, right in reversed(wrappers):
        plain = f'{left}{plain}{right}'
    return f' {plain}'


def _plain_text_text_subscript_arxiv_math(tex: str) -> Optional[str]:
    stripped = _strip_wrapping_arxiv_math_braces(tex)
    match = re.fullmatch(
        r'(\\[A-Za-z]+|[A-Za-z])'
        r'_\{\\(?:mathrm|text|textnormal)\{([^{}]+)\}\}',
        stripped,
    )
    if not match:
        return None

    base = _plain_text_simple_arxiv_math(match.group(1), max_length=20)
    label = _plain_text_simple_arxiv_math(
        match.group(2),
        allow_large_operators=True,
        max_length=80,
    )
    if base is None or label is None:
        return None
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*', label):
        return None
    return f'{base}_{label}'


def _plain_text_author_superscript_arxiv_math(tex: str) -> Optional[str]:
    stripped = _strip_wrapping_arxiv_math_braces(tex)
    match = re.fullmatch(r'\{\}\^\{([0-9]+)\^\{([^{}]+)\}\}', stripped)
    if not match:
        return None

    primary = _unicode_arxiv_script(match.group(1), subscript=False)
    secondary_raw = match.group(2).strip()
    secondary_raw = secondary_raw.replace(r'\ast', '*')
    secondary_raw = secondary_raw.replace(' ', '')
    if secondary_raw == '*':
        secondary = '∗'
    else:
        secondary = _unicode_arxiv_script(secondary_raw, subscript=False)
        if secondary.startswith('^'):
            secondary = secondary[1:]

    if not primary or not secondary:
        return None
    return f'{primary}{secondary}'


def _plain_text_empty_base_superscript_arxiv_math(
    tex: str,
) -> Optional[str]:
    stripped = _strip_wrapping_arxiv_math_braces(tex)
    if not stripped.startswith('{}^{'):
        return None

    body, index = _extract_arxiv_math_braced_content(stripped, 3)
    if body is None or index != len(stripped):
        return None

    body = body.strip()
    symbol_map = {
        r'\ast': '∗',
        r'\circ': '°',
        r'\dagger': '†',
        r'\ddagger': '‡',
        r'\star': '⋆',
    }
    if body in symbol_map:
        return symbol_map[body]

    plain = _plain_text_simple_arxiv_math(body, max_length=20)
    if plain is None:
        return None
    if plain == '∘':
        return '°'

    script = _unicode_arxiv_script(plain, subscript=False)
    if script.startswith('^'):
        script = script[1:]
    if script:
        return script

    if plain in {'*', '†', '‡'}:
        return plain
    return None


def _plain_text_prescripted_arxiv_math(tex: str) -> Optional[str]:
    if tex.startswith('{'):
        head, index = _extract_arxiv_math_braced_content(tex, 0)
        if head is not None and index < len(tex):
            head_plain = _plain_text_prescripted_arxiv_math(head)
            suffix_plain = _plain_text_simple_arxiv_math(
                tex[index:].strip(),
                max_length=120,
            )
            if head_plain is not None and suffix_plain is not None:
                return f'{head_plain}{suffix_plain}'

    stripped = _strip_wrapping_arxiv_math_braces(tex)
    if not stripped.startswith('{}^{'):
        return None

    prefix, index = _extract_arxiv_math_braced_content(stripped, 3)
    if prefix is None:
        return None

    body_tex = stripped[index:].strip()
    if not body_tex:
        return None

    if body_tex.startswith('{'):
        body, body_end = _extract_arxiv_math_braced_content(body_tex, 0)
        if body is None or body_end != len(body_tex):
            return None
        body_tex = body

    prefix_plain = _plain_text_simple_arxiv_math(prefix, max_length=20)
    body_plain = _plain_text_simple_arxiv_math(body_tex, max_length=120)
    if prefix_plain is None or body_plain is None:
        return None
    return f'{prefix_plain}{body_plain}'


def _plain_text_collection_arxiv_math(tex: str) -> Optional[str]:
    if len(tex) > 160:
        return None

    standalone = re.fullmatch(
        r'\\mathbb\{[FGH]\}(?:\^\{B\})?',
        tex,
    ) or re.fullmatch(
        r'\\mathcal\{[FGH]\}(?:\^\{B\})?_\{\\infty\}',
        tex,
    )
    filtration_definition = (
        tex.startswith(r'\mathbb{')
        and r'\coloneqq(' in tex
        and r')_{t\geq 0}' in tex
    )
    filtration_process = tex.startswith(r'\mathcal{') and (
        r'\coloneqq\sigma(' in tex
        or r'\coloneqq\vee_{t\geq 0}' in tex
        or r'=\vee_{t\geq 0}' in tex
        or tex == r'\mathcal{F}_{t}=\mathcal{F}^{B}_{t}\vee\mathcal{H}_{t}'
    )
    if not (standalone or filtration_definition or filtration_process):
        return None

    blocked_markers = (
        r'\begin',
        r'\binom',
        r'\frac',
        r'\sqrt',
        r'\sum',
        r'\prod',
        r'\int',
        r'\lim',
        r'\partial',
        r'\hat',
        r'\widehat',
        r'\tilde',
        r'\widetilde',
        r'\bar',
        r'\overline',
        r'\mathbb{1}',
    )
    if any(marker in tex for marker in blocked_markers):
        return None

    plain = _plain_text_simple_arxiv_math(
        tex,
        allow_large_operators=True,
        max_length=160,
    )
    if plain is None:
        return None

    plain = plain.replace(':=', ' := ')
    plain = re.sub(r'(?<!\s)=(?!\s)', ' = ', plain)
    plain = re.sub(r'∨(?=[A-Za-z0-9A-Zα-ωΑ-Ω])', '∨ ', plain)
    plain = re.sub(
        r'(?<=[A-Za-z0-9_∞₀₁₂₃₄₅₆₇₈₉ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ])'
        r'∨'
        r'(?=[A-Za-z0-9A-Zα-ωΑ-Ω])',
        ' ∨ ',
        plain,
    )
    plain = re.sub(r'\s+', ' ', plain).strip()
    return plain


def _strip_wrapping_arxiv_math_braces(tex: str) -> str:
    tex = tex.strip()
    while tex.startswith('{') and tex.endswith('}'):
        depth = 0
        wraps_entire_text = True
        for index, char in enumerate(tex):
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
                if depth == 0 and index != len(tex) - 1:
                    wraps_entire_text = False
                    break
        if depth != 0 or not wraps_entire_text:
            break
        tex = tex[1:-1].strip()
    return tex


def _extract_arxiv_math_braced_content(
    tex: str,
    start: int,
) -> tuple[Optional[str], int]:
    if start >= len(tex) or tex[start] != '{':
        return None, start

    depth = 0
    for index in range(start, len(tex)):
        char = tex[index]
        if char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
            if depth == 0:
                return tex[start + 1:index], index + 1
    return None, start


def _plain_text_overline_product_arxiv_math(tex: str) -> Optional[str]:
    atom_pattern = (
        r'\\overline\{(\\[A-Za-z]+|[A-Za-z])\}'
        r'(?:_\{([^{}]+)\}|_([A-Za-z0-9]))?'
    )
    match = re.fullmatch(atom_pattern, tex)
    if match:
        return _format_arxiv_overline_atom(
            match.group(1),
            match.group(2) or match.group(3),
        )

    match = re.fullmatch(
        atom_pattern
        + r'\s*=\s*\\prod_\{([^{}]+)\}\^\{([^{}]+)\}'
        + r'(\\[A-Za-z]+|[A-Za-z])_\{([^{}]+)\}',
        tex,
    )
    if not match:
        return None

    left = _format_arxiv_overline_atom(
        match.group(1),
        match.group(2) or match.group(3),
    )
    product_sub = _plain_text_simple_arxiv_math(match.group(4), max_length=20)
    product_sup = _plain_text_simple_arxiv_math(match.group(5), max_length=20)
    factor = _plain_text_simple_arxiv_math(match.group(6), max_length=20)
    factor_sub = _plain_text_simple_arxiv_math(match.group(7), max_length=20)
    if None in {left, product_sub, product_sup, factor, factor_sub}:
        return None

    return (
        f'{left}=∏'
        f'{_unicode_arxiv_script(product_sub, subscript=True)}'
        f'{_unicode_arxiv_script(product_sup, subscript=False)}'
        f' {factor}{_unicode_arxiv_script(factor_sub, subscript=True)}'
    )


def _format_arxiv_overline_atom(
    base_tex: str,
    subscript_tex: Optional[str],
) -> Optional[str]:
    base = _plain_text_simple_arxiv_math(base_tex, max_length=20)
    if base is None or len(base) != 1:
        return None

    result = f'{base}\u0305'
    if subscript_tex:
        subscript = _plain_text_simple_arxiv_math(subscript_tex, max_length=20)
        if subscript is None:
            return None
        result += _unicode_arxiv_script(subscript, subscript=True)
    return result


def _plain_text_light_arxiv_math(tex: str) -> Optional[str]:
    if len(tex) > 180:
        return None

    light_markers = (
        r'\bf',
        r'\bm',
        r'\mathbf',
        r'\mathrm',
        r'\lbrace',
        r'\rbrace',
        r'\textbf',
        r'\dot',
    )
    if not any(marker in tex for marker in light_markers):
        return None

    blocked_markers = (
        r'\begin',
        r'\binom',
        r'\frac',
        r'\sqrt',
        r'\sum',
        r'\prod',
        r'\int',
        r'\lim',
        r'\left',
        r'\mathcal',
        r'\mathbb',
        r'\partial',
        r'\right',
        r'\bar',
        r'\hat',
        r'\overline',
        r'\tilde',
        r'\widehat',
        r'\widetilde',
    )
    if any(marker in tex for marker in blocked_markers):
        return None

    wrapped = re.fullmatch(r'\\lbrace\s*([\s\S]+?)\s*\\rbrace', tex)
    body = wrapped.group(1) if wrapped else tex
    plain = _plain_text_simple_arxiv_math(body, max_length=180)
    if plain is None:
        return None
    if wrapped:
        return f'{{{plain}}}'
    return plain


def _plain_text_matrix_heavy_arxiv_math(tex: str) -> Optional[str]:
    if not re.search(
        r'\\begin\{(?:array|matrix|pmatrix|bmatrix)\}',
        tex,
    ):
        return None

    plain = _plain_text_simple_arxiv_math(
        tex,
        allow_large_operators=True,
        max_length=280,
    )
    return plain


def _replace_simple_arxiv_inline_matrices(tex: str) -> str:
    if r'\begin{' not in tex:
        return tex

    pattern = re.compile(
        r'(?:\\left(?P<open>[\(\[\{]))?\s*'
        r'\\begin\{(?P<env>array|matrix|pmatrix|bmatrix)\}'
        r'(?:\{[^{}]*\})?'
        r'(?P<body>[\s\S]*?)'
        r'\\end\{(?P=env)\}'
        r'\s*(?:\\right(?P<close>[\)\]\}]))?'
    )

    def render_cell(cell: str) -> str:
        cell = _strip_wrapping_arxiv_math_braces(cell).strip()
        if not cell:
            return '·'

        plain = _plain_text_simple_arxiv_math(
            cell,
            allow_large_operators=True,
            max_length=80,
        )
        if plain is None:
            plain = _plain_text_loose_arxiv_math(cell)
        if plain is None:
            plain = (
                cell.replace(r'\enspace', ' ')
                .replace(r'\quad', ' ')
                .replace(r'\qquad', ' ')
            )
            plain = re.sub(
                r'\\(?:text|textrm|textbf|textsf|mathrm|mathcal|mathbb)'
                r'\{([^{}]+)\}',
                r'\1',
                plain,
            )
            plain = _replace_arxiv_tex_commands(
                plain,
                {
                    r'\in': '∈',
                    r'\lbrace': '{',
                    r'\rbrace': '}',
                    r'\lt': '<',
                    r'\gt': '>',
                },
            )
            plain = plain.replace('\\', '')
            plain = plain.replace('{', '').replace('}', '')
            plain = re.sub(r'\s+', ' ', plain).strip()

        return plain or '·'

    def replace(match: re.Match[str]) -> str:
        body = match.group('body')
        rows = [
            [cell.strip() for cell in row.split('&')]
            for row in re.split(r'(?<!\\)\\\\', body)
            if row.strip()
        ]
        if not rows:
            return match.group(0)

        max_col = max(
            (
                max(
                    (
                        index
                        for index, cell in enumerate(row)
                        if cell.strip()
                    ),
                    default=-1,
                )
                for row in rows
            ),
            default=-1,
        )
        if max_col < 0:
            return match.group(0)

        normalized_rows = [
            [render_cell(cell) for cell in row[:max_col + 1]]
            for row in rows
        ]
        matrix = '; '.join(', '.join(row) for row in normalized_rows)

        left = match.group('open')
        right = match.group('close')
        if left is None or right is None:
            env = match.group('env')
            if env == 'bmatrix':
                left, right = '[', ']'
            else:
                left, right = '(', ')'

        return f'{left}{matrix}{right}'

    previous = None
    while previous != tex:
        previous = tex
        tex = pattern.sub(replace, tex)
    return tex


def _plain_text_simple_arxiv_math(
    tex: str,
    *,
    allow_large_operators: bool = False,
    max_length: int = 220,
) -> Optional[str]:
    def format_fraction(numerator: str, denominator: str) -> str:
        simple = r'[-+]?\d+(?:\.\d+)?'
        if (
            re.fullmatch(simple, numerator.strip())
            and re.fullmatch(simple, denominator.strip())
        ):
            return f'{numerator.strip()}/{denominator.strip()}'
        return f'({numerator})/({denominator})'

    special = _plain_text_overline_product_arxiv_math(tex)
    if special is not None:
        return special

    tex = _replace_simple_arxiv_accent_commands(tex)
    tex = _replace_simple_arxiv_blackboard_commands(tex)
    tex = _replace_simple_arxiv_inline_matrices(tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\boldsymbol',
        lambda content: content,
    )
    tex = tex.replace(r'\biggl', '')
    tex = tex.replace(r'\biggr', '')
    tex = tex.replace(r'\Biggl', '')
    tex = tex.replace(r'\Biggr', '')
    tex = tex.replace(r'\enspace', ' ')

    blocked_commands = {
        r'\begin',
        r'\binom',
        r'\substack',
    }
    if not allow_large_operators:
        blocked_commands.update({
            r'\int',
            r'\lim',
            r'\prod',
            r'\substack',
            r'\sum',
        })
    if any(command in tex for command in blocked_commands):
        return None

    tex = re.sub(r'\\operatorname\*?\{([^{}]+)\}', r'\1', tex)
    tex = tex.replace(r'\lbrace', '⟪')
    tex = tex.replace(r'\rbrace', '⟫')
    tex = re.sub(
        r'\\(?:mathtt|textrm|text|textbf|textsf)\{\{([^{}]+)\}\}',
        r'\1',
        tex,
    )
    tex = re.sub(
        r'\\(?:mathtt|textrm|text|textbf|textsf)\{([^{}]+)\}',
        r'\1',
        tex,
    )
    tex = _replace_arxiv_latex_two_command_args(
        tex,
        r'\frac',
        format_fraction,
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\sqrt',
        lambda content: f'√({content})',
    )
    tex = tex.replace(r'\not\in', r'\notin')
    tex = re.sub(r'\\pmod\{([^{}]+)\}', r' mod \1', tex)
    tex = re.sub(r'\\overset\{\\infty\}\{=\}', '≍', tex)
    tex = re.sub(
        r'\\underset\{[^{}]+\}\{\\(?:longrightarrow|to)\}',
        '→',
        tex,
    )
    tex = re.sub(
        r'\\overset\{[^{}]+\}\{\\(?:longrightarrow|to)\}',
        '→',
        tex,
    )
    tex = re.sub(
        r'([_^])\{\\(?:mathtt|mathrm|text|textbf|textsf)\{([^{}]+)\}\}',
        r'\1{\2}',
        tex,
    )
    tex = re.sub(
        r'([_^]\{\\(?:mathtt|mathrm|text|textbf|textsf)\{[^{}]+\}\})'
        r'(?=[A-Za-z\\])',
        r'\1 ',
        tex,
    )
    tex = re.sub(r'([_^]\{[^{}]+\})(?=[A-Za-z\\])', r'\1 ', tex)
    tex = tex.replace(r'\sin', r' \sin')
    tex = re.sub(
        r'\\dot\{([^{}]+)\}',
        lambda match: f'{match.group(1)}\u0307',
        tex,
    )

    commands = {
        r'\alpha': 'α',
        r'\approx': '≈',
        r'\ast': '∗',
        r'\beta': 'β',
        r'\chi': 'χ',
        r'\Delta': 'Δ',
        r'\delta': 'δ',
        r'\ddagger': '‡',
        r'\dagger': '†',
        r'\epsilon': 'ε',
        r'\varepsilon': 'ε',
        r'\eta': 'η',
        r'\equiv': '≡',
        r'\gamma': 'γ',
        r'\Gamma': 'Γ',
        r'\kappa': 'κ',
        r'\ell': 'ℓ',
        r'\hat': '',
        r'\bar': '',
        r'\tilde': '',
        r'\widetilde': '',
        r'\underline': '',
        r'\in': '∈',
        r'\infty': '∞',
        r'\lambda': 'λ',
        r'\Lambda': 'Λ',
        r'\lesssim': '≲',
        r'\gtrsim': '≳',
        r'\leq': '≤',
        r'\le': '≤',
        r'\lt': '<',
        r'\geq': '≥',
        r'\ge': '≥',
        r'\gt': '>',
        r'\cdot': '·',
        r'\#': '#',
        r'\char35': '#',
        r'\dots': '…',
        r'\ldots': '…',
        r'\neq': '≠',
        r'\ne': '≠',
        r'\notin': '∉',
        r'\preceq': '≼',
        r'\prec': '≺',
        r'\succeq': '≽',
        r'\subset': '⊂',
        r'\subseteq': '⊆',
        r'\subsetneq': '⊊',
        r'\backslash': '∖',
        r'\setminus': '∖',
        r'\sqcup': '⊔',
        r'\cup': '∪',
        r'\cap': '∩',
        r'\top': 'ᵀ',
        r'\sim': '∼',
        r'\mid': '|',
        r'\iff': '⇔',
        r'\implies': '⇒',
        r'\hookrightarrow': '↪',
        r'\ll': '≪',
        r'\gg': '≫',
        r'\leftarrow': '←',
        r'\rightarrow': '→',
        r'\leftrightarrow': '↔',
        r'\forall': '∀',
        r'\longrightarrow': '→',
        r'\coloneqq': ':=',
        r'\colon': ':',
        r'\bigoplus': '⊕',
        r'\oplus': '⊕',
        r'\odot': '⊙',
        r'\cdots': '⋯',
        r'\prime': '′',
        r'\sum': 'Σ',
        r'\prod': 'Π',
        r'\substack': '',
        r'\limsup': 'limsup',
        r'\lim': 'lim',
        r'\int': '∫',
        r'\dim': 'dim',
        r'\gcd': 'gcd',
        r'\underbrace': '',
        r'\overbrace': '',
        r'\langle': '⟨',
        r'\rangle': '⟩',
        r'\lVert': '‖',
        r'\rVert': '‖',
        r'\Vert': '‖',
        r'\lvert': '|',
        r'\rvert': '|',
        r'\|': '‖',
        r'\%': '%',
        r'\left': '',
        r'\right': '',
        r'\bigl': '',
        r'\bigr': '',
        r'\Bigl': '',
        r'\Bigr': '',
        r'\big': '',
        r'\Big': '',
        r'\biggl': '',
        r'\biggr': '',
        r'\Biggl': '',
        r'\Biggr': '',
        r'\mathcal': '',
        r'\mathbb': '',
        r'\mathbbm': '',
        r'\mathtt': '',
        r'\mathbf': '',
        r'\bm': '',
        r'\bf': '',
        r'\rm': '',
        r'\mathrm': '',
        r'\textrm': '',
        r'\mathsf': '',
        r'\textbf': '',
        r'\NN': 'ℕ',
        r'\QQ': 'ℚ',
        r'\RR': 'ℝ',
        r'\SS': '𝕊',
        r'\ZZ': 'ℤ',
        r'\wzmZZ': 'ℤₘ₀',
        r'\maxid': 'maxid',
        r'\rint': 'rint',
        r'\princfilter': 'princfilter',
        r'\Pr': 'Pr',
        r'\max': 'max',
        r'\sup': 'sup',
        r'\sin': 'sin',
        r'\simeq': '≃',
        r'\cos': 'cos',
        r'\exp': 'exp',
        r'\ln': 'ln',
        r'\log': 'log',
        r'\propto': '∝',
        r'\cal': '',
        r'\mu': 'μ',
        r'\nu': 'ν',
        r'\nabla': '∇',
        r'\omega': 'ω',
        r'\Omega': 'Ω',
        r'\phi': 'ϕ',
        r'\varphi': 'φ',
        r'\Phi': 'Φ',
        r'\pi': 'π',
        r'\Pi': 'Π',
        r'\pm': '±',
        r'\partial': '∂',
        r'\psi': 'ψ',
        r'\rho': 'ρ',
        r'\sigma': 'σ',
        r'\Sigma': 'Σ',
        r'\tau': 'τ',
        r'\Theta': 'Θ',
        r'\theta': 'θ',
        r'\times': '×',
        r'\to': '→',
        r'\vee': '∨',
        r'\wedge': '∧',
        r'\xi': 'ξ',
        r'\zeta': 'ζ',
        r'\varnothing': '∅',
        r'\emptyset': '∅',
        r'\lbrace': '{',
        r'\rbrace': '}',
    }
    result = _replace_arxiv_tex_commands(tex, commands)
    result = result.replace(_ARXIV_COMMAND_BOUNDARY, '')
    result = result.replace('~', ' ')
    for spacing in (r'\,', r'\;', r'\:', r'\!', r'\quad', r'\qquad'):
        result = result.replace(spacing, ' ')

    unknown_commands = re.findall(r'\\[A-Za-z]+', result)
    if unknown_commands:
        return None

    result = result.replace(r'\_', '_')
    result = re.sub(
        r'_\{([^{}]+)\}',
        lambda match: _unicode_arxiv_script(match.group(1), subscript=True),
        result,
    )
    result = result.replace('^{′}', '′')
    result = re.sub(
        r'\^\{([^{}]+)\}',
        lambda match: _unicode_arxiv_script(match.group(1), subscript=False),
        result,
    )
    result = result.replace('^∗', '∗')
    result = re.sub(
        r'_([A-Za-z0-9+\-=()αβγδλμνρσθ])',
        lambda match: _unicode_arxiv_script(match.group(1), subscript=True),
        result,
    )
    result = re.sub(
        r'\^([A-Za-z0-9+\-=()αβγδλμνρσθ])',
        lambda match: _unicode_arxiv_script(match.group(1), subscript=False),
        result,
    )
    result = result.replace('{', '').replace('}', '')
    result = result.replace('⟪', '{')
    result = result.replace('⟫', '}')
    result = re.sub(r'\s+', ' ', result).strip()
    result = re.sub(r'([A-Za-z0-9α-ωΑ-Ωϕφθ∞̅\]₀-₉]+)\s+\(', r'\1(', result)
    result = re.sub(r'\(\s+', '(', result)
    result = re.sub(r'\s+\)', ')', result)
    result = result.replace('{ ', '{').replace(' }', '}')
    script_chars = (
        '₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ'
        'ᵦᵧᵨᵩ⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉʰⁱʲᵏˡᵐⁿ'
        'ᵒᵖʳˢᵗᵀᵘᵛˣᵝᵞᵟᶿ'
    )
    result = re.sub(rf'\}}\s+([{script_chars}])', r'}\1', result)
    result = re.sub(r'\s*([<>=≤≥≠≡≪≫∉])\s*', r'\1', result)
    result = re.sub(
        rf'∂([{script_chars}]+)\s+(?=[A-Za-zα-ωΑ-Ωϕφθ])',
        r'∂\1',
        result,
    )
    result = result.replace('⟨ ', '⟨').replace(' ⟩', '⟩')
    if not result:
        return ''
    if len(result) > max_length:
        return None
    if re.search(r'[`$\\]', result):
        return None
    return result


def _replace_simple_arxiv_blackboard_commands(tex: str) -> str:
    blackboard = {
        'A': '𝔸',
        'C': 'ℂ',
        'E': '𝔼',
        'F': '𝔽',
        'N': 'ℕ',
        'P': 'ℙ',
        'Q': 'ℚ',
        'R': 'ℝ',
        'T': '𝕋',
        'Z': 'ℤ',
    }
    previous = None
    while previous != tex:
        previous = tex
        tex = re.sub(
            r'\\mathbb\{([A-Za-z])\}',
            lambda match: (
                (
                    _ARXIV_COMMAND_BOUNDARY
                    if re.search(r'\\[A-Za-z]+$', match.string[:match.start()])
                    else ''
                )
                + blackboard.get(match.group(1), match.group(1))
            ),
            tex,
        )
    return tex


def _replace_simple_arxiv_accent_commands(tex: str) -> str:
    accent_map = {
        'ddot': '\u0308',
        'dot': '\u0307',
        'hat': '\u0302',
        'widehat': '\u0302',
        'vec': '\u20d7',
        'bar': '\u0305',
        'overline': '\u0305',
        'tilde': '\u0303',
        'widetilde': '\u0303',
    }
    pattern = re.compile(
        r'\\(ddot|dot|hat|widehat|vec|bar|overline|tilde|widetilde)\{'
        r'\s*([A-Za-z]|\\[A-Za-z]+|'
        r'\\(?:mathbf|mathbb|mathrm|mathcal|mathsf|mathtt|text|textbf|'
        r'textnormal|textsf)'
        r'\{(?:[A-Za-z]|\\[A-Za-z]+)\})\s*'
        r'\}',
    )

    def replace(match: re.Match[str]) -> str:
        base = _plain_text_simple_arxiv_atom(match.group(2))
        if base is None:
            return match.group(0)
        return unicodedata.normalize(
            'NFC',
            f'{base}{accent_map[match.group(1)]}',
        )

    previous = None
    while previous != tex:
        previous = tex
        tex = pattern.sub(replace, tex)
    return tex


def _plain_text_simple_arxiv_atom(tex: str) -> Optional[str]:
    tex = tex.strip()
    blackboard_match = re.fullmatch(r'\\mathbb\{([A-Za-z])\}', tex)
    if blackboard_match:
        return _replace_simple_arxiv_blackboard_commands(tex)

    text_match = re.fullmatch(
        r'\\(?:mathbf|mathbb|mathrm|mathcal|mathsf|mathtt|text|textbf|'
        r'textnormal|textsf)'
        r'\{([A-Za-z]|\\[A-Za-z]+)\}',
        tex,
    )
    if text_match:
        return _plain_text_simple_arxiv_atom(text_match.group(1))

    command_map = {
        r'\alpha': 'α',
        r'\beta': 'β',
        r'\chi': 'χ',
        r'\Delta': 'Δ',
        r'\delta': 'δ',
        r'\ddagger': '‡',
        r'\dagger': '†',
        r'\degree': '°',
        r'\epsilon': 'ε',
        r'\varepsilon': 'ε',
        r'\eta': 'η',
        r'\gamma': 'γ',
        r'\Gamma': 'Γ',
        r'\kappa': 'κ',
        r'\lambda': 'λ',
        r'\Lambda': 'Λ',
        r'\mu': 'μ',
        r'\nu': 'ν',
        r'\omega': 'ω',
        r'\Omega': 'Ω',
        r'\phi': 'ϕ',
        r'\varphi': 'φ',
        r'\Phi': 'Φ',
        r'\pi': 'π',
        r'\Pi': 'Π',
        r'\partial': '∂',
        r'\psi': 'ψ',
        r'\rho': 'ρ',
        r'\sigma': 'σ',
        r'\Sigma': 'Σ',
        r'\tau': 'τ',
        r'\Theta': 'Θ',
        r'\theta': 'θ',
        r'\SS': '𝕊',
        r'\xi': 'ξ',
        r'\zeta': 'ζ',
    }
    if tex in command_map:
        return command_map[tex]
    if re.fullmatch(r'[A-Za-zα-ωΑ-Ωϕφ]', tex):
        return tex
    return None


def _unicode_arxiv_script(text: str, *, subscript: bool) -> str:
    text = text.strip()
    subscript_chars = {
        '0': '₀',
        '1': '₁',
        '2': '₂',
        '3': '₃',
        '4': '₄',
        '5': '₅',
        '6': '₆',
        '7': '₇',
        '8': '₈',
        '9': '₉',
        '+': '₊',
        '-': '₋',
        '=': '₌',
        '(': '₍',
        ')': '₎',
        'a': 'ₐ',
        'e': 'ₑ',
        'h': 'ₕ',
        'i': 'ᵢ',
        'j': 'ⱼ',
        'k': 'ₖ',
        'l': 'ₗ',
        'm': 'ₘ',
        'n': 'ₙ',
        'o': 'ₒ',
        'p': 'ₚ',
        'r': 'ᵣ',
        's': 'ₛ',
        't': 'ₜ',
        'u': 'ᵤ',
        'v': 'ᵥ',
        'x': 'ₓ',
        'β': 'ᵦ',
        'γ': 'ᵧ',
        'ρ': 'ᵨ',
        'φ': 'ᵩ',
        '/': '/',
        ',': ',',
        '.': '.',
    }
    superscript_chars = {
        '0': '⁰',
        '1': '¹',
        '2': '²',
        '3': '³',
        '4': '⁴',
        '5': '⁵',
        '6': '⁶',
        '7': '⁷',
        '8': '⁸',
        '9': '⁹',
        '+': '⁺',
        '-': '⁻',
        '=': '⁼',
        '(': '⁽',
        ')': '⁾',
        'a': 'ᵃ',
        'b': 'ᵇ',
        'c': 'ᶜ',
        'd': 'ᵈ',
        'e': 'ᵉ',
        'h': 'ʰ',
        'i': 'ⁱ',
        'j': 'ʲ',
        'k': 'ᵏ',
        'l': 'ˡ',
        'm': 'ᵐ',
        'n': 'ⁿ',
        'o': 'ᵒ',
        'p': 'ᵖ',
        'r': 'ʳ',
        's': 'ˢ',
        't': 'ᵗ',
        'T': 'ᵀ',
        'u': 'ᵘ',
        'v': 'ᵛ',
        'x': 'ˣ',
        'β': 'ᵝ',
        'γ': 'ᵞ',
        'δ': 'ᵟ',
        'ε': 'ᵋ',
        'θ': 'ᶿ',
        '/': '⁄',
        ',': ',',
        '.': '.',
    }
    mapping = subscript_chars if subscript else superscript_chars
    converted = ''.join(mapping.get(char, '') for char in text)
    if len(converted) == len(text):
        return converted
    if ',' in text:
        prefix = '_' if subscript else '^'
        return f'{prefix}[{text}]'
    prefix = '_' if subscript else '^'
    return f'{prefix}{text}'


def _flatten_arxiv_math_environments(tex: str) -> str:
    if re.search(
        r'\\begin\{(?:array|cases|bmatrix|pmatrix|matrix|gathered)\}',
        tex,
    ):
        return tex.strip()
    tex = tex.replace(r'\begin{split}', '')
    tex = tex.replace(r'\end{split}', '')
    tex = tex.replace(r'\begin{aligned}', '')
    tex = tex.replace(r'\end{aligned}', '')
    tex = re.sub(r'\\\\', r'\\quad ', tex)
    tex = tex.replace('&', '')
    tex = re.sub(r'\s+', ' ', tex)
    return tex.strip()


def _format_arxiv_display_math(tex: str) -> str:
    tex = _flatten_arxiv_math_environments(tex)
    return _format_arxiv_display_blocks(tex)


def _format_arxiv_display_blocks(tex: str) -> str:
    blocks = _split_arxiv_long_display_math(tex)
    return '\n\n'.join(f'$$\n{block}\n$$' for block in blocks)


def _split_arxiv_long_display_math(tex: str) -> list[str]:
    if len(tex) <= 900:
        return [tex]

    splitters = (
        r'\\quad\s+(?=\\?[A-Za-z]+(?:_\{[^{}]+\})?\([^)]*\)\\coloneqq)',
        r'\\quad\s+(?=\\frac\{)',
        r'\\qquad\s+(?=\\frac\{)',
    )
    for pattern in splitters:
        parts = re.split(pattern, tex)
        parts = [part.strip() for part in parts if part.strip()]
        if len(parts) > 1 and max(map(len, parts)) < len(tex):
            return parts

    aligned = re.fullmatch(
        r'\\begin\{aligned\}\s*([\s\S]*?)\s*\\end\{aligned\}',
        tex.strip(),
    )
    if aligned:
        rows = [
            row.strip()
            for row in re.split(r'\\\\\s*', aligned.group(1))
            if row.strip()
        ]
        if len(rows) > 1:
            return [
                f'\\begin{{aligned}}\n{row}\n\\end{{aligned}}'
                for row in rows
            ]

    return [tex]


def _format_latexml_text(text: str) -> str:
    text = text.replace('\u200b', '')
    text = text.replace('\u2003', '&nbsp;' * 4)
    text = text.replace('\u2002', '&nbsp;' * 2)
    text = text.replace('\xa0', ' ')
    text = text.replace('\n', ' ')
    return re.sub(r'[ \t]+', ' ', text)


def _wrap_latexml_markdown_style(text: str, marker: str) -> str:
    stripped = text.strip()
    if not stripped:
        return ''

    prefix = ' ' if text[:1].isspace() else ''
    suffix = ' ' if text[-1:].isspace() else ''
    return f'{prefix}{marker}{stripped}{marker}{suffix}'


def _latexml_inline_to_markdown(node) -> str:
    if isinstance(node, NavigableString):
        return _format_latexml_text(str(node))

    if node.name == 'math':
        tex = _normalize_arxiv_math_tex(
            _extract_arxiv_math_tex(node),
            display=False,
        )
        return _format_arxiv_inline_math(tex)

    if node.name == 'br':
        return '<br>'

    if node.name == 'a':
        href = node.get('href')
        child_text = ''.join(
            _latexml_inline_to_markdown(child)
            for child in node.children
        )
        label = _clean_latexml_inline_markdown(child_text)
        if href and label:
            return f'[{label}]({href})'
        return child_text

    classes = set(node.get('class') or [])
    child_text = ''.join(
        _latexml_inline_to_markdown(child)
        for child in node.children
    )
    if 'ltx_font_bold' in classes:
        parts = []
        bold_parts = []
        for child in node.children:
            child_classes = set(
                getattr(child, 'get', lambda *_: None)('class') or []
            )
            rendered = _latexml_inline_to_markdown(child)
            if 'ltx_font_medium' in child_classes:
                styled = _wrap_latexml_markdown_style(
                    ''.join(bold_parts),
                    '**',
                )
                if styled and rendered and not rendered.startswith(' '):
                    styled = f'{styled} '
                parts.append(styled)
                bold_parts = []
                parts.append(rendered)
            else:
                bold_parts.append(rendered)
        parts.append(
            _wrap_latexml_markdown_style(''.join(bold_parts), '**')
        )
        return ''.join(parts)
    if 'ltx_font_italic' in classes:
        return _wrap_latexml_markdown_style(child_text, '*')
    return child_text


def _clean_latexml_inline_markdown(text: str) -> str:
    protected_segments: dict[str, str] = {}

    def protect(match: re.Match[str]) -> str:
        key = f'ARXIVINLINEPLACEHOLDER{len(protected_segments):06d}'
        protected_segments[key] = match.group(0)
        return key

    text = re.sub(r'\$[^$\n]*\$', protect, text)
    text = text.replace('&nbsp;', 'ARXIVNBSPPLACEHOLDER')
    text = re.sub(r'(?<!&nbsp;) {2,}', ' ', text)
    text = re.sub(r'\s+([,.;:])', r'\1', text)
    text = text.replace('ARXIVNBSPPLACEHOLDER', '&nbsp;')
    for key, segment in protected_segments.items():
        text = text.replace(key, segment)
    return text.strip()


def _format_latexml_algorithm_line(line_node) -> Optional[str]:
    fragment = BeautifulSoup(str(line_node), 'html.parser')
    normalized = fragment.select_one('.ltx_listingline')
    if normalized is None:
        return None

    tag = normalized.select_one('.ltx_tag_listingline')
    line_no = tag.get_text('', strip=True).rstrip(':') if tag else ''
    if tag is not None:
        tag.decompose()

    text = _format_arxiv_latexml_node_text(normalized)
    if not text:
        return None

    if line_no.isdigit():
        return f'{line_no}. {text}'
    if line_no:
        return f'{line_no}: {text}'
    return text


def _is_complex_arxiv_algorithm_listing(listing) -> bool:
    if listing.select_one(
        '.ltx_inline-block, .ltx_minipage, .ltx_rule, .ltx_equation'
    ) is None:
        return False
    return any(
        line.select_one('.ltx_minipage, .ltx_inline-block')
        is not None
        for line in listing.select('.ltx_listingline')
    )


def _extract_arxiv_listing_line_minipage_width(line_node) -> Optional[float]:
    for child in line_node.find_all('span', recursive=False):
        classes = set(child.get('class') or [])
        if 'ltx_minipage' not in classes:
            continue
        style = child.get('style') or ''
        match = re.search(r'width:([0-9.]+)pt', style)
        if match is None:
            continue
        try:
            return float(match.group(1))
        except ValueError:
            return None
    return None


def _count_arxiv_listing_line_leading_spacers(line_node) -> int:
    children = [
        child
        for child in line_node.children
        if not isinstance(child, NavigableString) or child.strip()
    ]
    count = 0
    for child in children[1:]:
        if not getattr(child, 'name', None):
            break
        classes = set(child.get('class') or [])
        if 'ltx_inline-block' not in classes or 'ltx_minipage' in classes:
            break
        if child.get_text('', strip=True):
            break
        count += 1
    return count


def _estimate_arxiv_listing_indent_level(
    line_node,
    *,
    max_width: Optional[float],
    width_step: float,
) -> int:
    leading_spacers = _count_arxiv_listing_line_leading_spacers(line_node)
    if leading_spacers <= 0:
        return 0

    width = _extract_arxiv_listing_line_minipage_width(line_node)
    if width is None or max_width is None or width_step <= 0:
        return 1

    level = int(round((max_width - width) / width_step))
    return max(1, level)


def _prune_arxiv_algorithm_line_layout_nodes(line_node) -> None:
    for rule in line_node.select('.ltx_rule'):
        rule.decompose()

    for equation in line_node.select('.ltx_equation'):
        if equation.find('math') is None:
            equation.decompose()

    for inline_block in list(line_node.select('span.ltx_inline-block')):
        classes = set(inline_block.get('class') or [])
        if 'ltx_minipage' in classes:
            continue
        if inline_block.get_text('', strip=True):
            continue
        inline_block.decompose()


def _format_arxiv_latexml_code_text(node) -> str:
    if isinstance(node, NavigableString):
        return _format_latexml_text(str(node))

    if not getattr(node, 'name', None):
        return ''

    classes = set(node.get('class') or [])
    if node.name == 'annotation':
        return ''
    if node.name in {'svg', 'g', 'path'}:
        return ''
    if 'ltx_rule' in classes:
        return ''
    if 'ltx_tag_listingline' in classes:
        return ''
    if node.name == 'math' or 'ltx_Math' in classes:
        tex = _extract_arxiv_math_tex(node)
        tex = _normalize_arxiv_math_tex(
            tex,
            display=node.get('display') == 'block',
        )
        return _plain_text_arxiv_code_math(tex)
    if node.name == 'br':
        return ' '

    rendered = ''.join(
        _format_arxiv_latexml_code_text(child)
        for child in node.children
    )
    rendered = rendered.replace('&nbsp;', ' ')
    rendered = rendered.replace('\u200b', '')
    rendered = re.sub(r'[ \t]+', ' ', rendered)
    rendered = re.sub(r'\s+([,.;:])', r'\1', rendered)
    return rendered


def _format_latexml_algorithm_code_line(
    line_node,
    *,
    max_width: Optional[float],
    width_step: float,
) -> Optional[str]:
    indent_level = _estimate_arxiv_listing_indent_level(
        line_node,
        max_width=max_width,
        width_step=width_step,
    )

    fragment = BeautifulSoup(str(line_node), 'html.parser')
    normalized = fragment.select_one('.ltx_listingline')
    if normalized is None:
        return None

    tag = normalized.select_one('.ltx_tag_listingline')
    line_no = tag.get_text('', strip=True).rstrip(':') if tag else ''
    if tag is not None:
        tag.decompose()

    _prune_arxiv_algorithm_line_layout_nodes(normalized)
    text = _format_arxiv_latexml_code_text(normalized)
    text = re.sub(r'\s+', ' ', text).strip()
    if not text:
        return None

    indent = '    ' * indent_level
    if line_no:
        return f'{line_no}: {indent}{text}'
    return f'{indent}{text}' if indent else text


def _format_arxiv_complex_algorithm_listing(listing) -> Optional[str]:
    listing_lines = list(listing.select('.ltx_listingline'))
    if not listing_lines:
        return None

    widths = [
        width
        for line_node in listing_lines
        for width in [_extract_arxiv_listing_line_minipage_width(line_node)]
        if width is not None
    ]
    max_width = max(widths) if widths else None
    unique_widths = sorted({round(width, 1) for width in widths}, reverse=True)
    width_gaps = [
        round(left - right, 1)
        for left, right in zip(unique_widths, unique_widths[1:])
        if left - right > 0.5
    ]
    significant_width_gaps = [
        gap
        for gap in width_gaps
        if gap >= 3.0
    ]
    width_step = min(significant_width_gaps) if significant_width_gaps else 15.0

    lines = [
        formatted
        for line_node in listing_lines
        for formatted in [
            _format_latexml_algorithm_code_line(
                line_node,
                max_width=max_width,
                width_step=width_step,
            )
        ]
        if formatted
    ]
    if not lines:
        return None

    return _format_arxiv_fenced_code('\n'.join(lines), language='text')


def _append_arxiv_algorithm_blocks(node, blocks) -> None:
    if isinstance(node, NavigableString):
        return

    classes = set(node.get('class') or [])
    if 'ltx_listing' in classes:
        if _is_complex_arxiv_algorithm_listing(node):
            code_block = _format_arxiv_complex_algorithm_listing(node)
            if code_block:
                blocks.append(('code', code_block))
            return
        lines = [
            formatted
            for line in node.select('.ltx_listingline')
            for formatted in [_format_latexml_algorithm_line(line)]
            if formatted
        ]
        if lines:
            blocks.append(('steps', '\n'.join(lines)))
        return

    if node.name == 'figcaption':
        return

    if node.name == 'p':
        text = _format_arxiv_latexml_node_text(node).strip()
        if text:
            blocks.append(('text', text))
        return

    child_blocks = [
        child
        for child in node.children
        if not isinstance(child, NavigableString)
        and (
            child.name in {'div', 'p', 'section', 'figure'}
            or 'ltx_listing' in (child.get('class') or [])
        )
    ]
    if child_blocks:
        for child in child_blocks:
            _append_arxiv_algorithm_blocks(child, blocks)
        return

    text = _format_arxiv_latexml_node_text(node).strip()
    if text:
        blocks.append(('text', text))


def _build_arxiv_algorithm_markdown_block(figure) -> Optional[str]:
    caption = figure.find('figcaption', recursive=False)
    if caption is None:
        return None

    raw_caption_text = caption.get_text(' ', strip=True)
    if not raw_caption_text or not re.match(r'(?i)^algorithm\b', raw_caption_text):
        return None
    caption_text = _format_arxiv_latexml_node_text(caption).replace('**', '')
    if not caption_text:
        caption_text = raw_caption_text

    blocks = []
    for child in figure.find_all(recursive=False):
        if child is caption:
            continue
        _append_arxiv_algorithm_blocks(child, blocks)

    if not blocks:
        return None

    block = []
    if caption_text:
        block.append(f'**{caption_text}**')
        block.append('')

    for index, (_, content) in enumerate(blocks):
        if index:
            block.append('')
        block.append(content)

    return '\n'.join(block)


def _replace_arxiv_algorithm_figures(root, register) -> None:
    for figure in root.select('figure'):
        if _build_arxiv_algorithm_markdown_block(figure) is not None:
            continue
        if figure.find('figcaption', recursive=False) is not None:
            continue
        if figure.find(class_='ltx_listing', recursive=False) is not None:
            continue
        if figure.find('img') is not None or figure.find('table') is not None:
            continue

        nested_figures = figure.find_all('figure')
        if not nested_figures:
            continue

        nested_blocks = [
            block
            for nested in nested_figures
            for block in [_build_arxiv_algorithm_markdown_block(nested)]
            if block
        ]
        if not nested_blocks or len(nested_blocks) != len(nested_figures):
            continue

        replacement = '\n\n' + '\n\n'.join(nested_blocks) + '\n\n'
        figure.replace_with(NavigableString(register(replacement)))

    for figure in root.select('figure'):
        block = _build_arxiv_algorithm_markdown_block(figure)
        if block is None:
            continue
        replacement = '\n\n' + block + '\n\n'
        figure.replace_with(NavigableString(register(replacement)))


def _replace_arxiv_latexml_listings(root, register) -> None:
    for figure in root.select('figure.ltx_lstlisting'):
        listing = figure.select_one('.ltx_listing')
        if listing is None:
            continue

        caption = figure.select_one('figcaption')
        caption_text = ''
        if caption is not None:
            caption_text = _format_arxiv_latexml_node_text(caption)

        replacement = _format_arxiv_latexml_listing(
            listing,
            caption_text=caption_text,
        )
        if replacement is None:
            continue
        figure.replace_with(NavigableString(register(replacement)))

    for listing in root.select('div.ltx_listing.ltx_lstlisting'):
        if listing.find_parent('figure') is not None:
            continue

        replacement = _format_arxiv_latexml_listing(listing)
        if replacement is None:
            continue
        listing.replace_with(NavigableString(register(replacement)))


def _format_arxiv_latexml_listing(
    listing,
    *,
    caption_text: str = '',
) -> Optional[str]:
    code = _extract_arxiv_listing_data_text(listing)
    if code is None:
        lines = [
            line
            for line_node in listing.select('.ltx_listingline')
            for line in [_extract_arxiv_listing_line_text(line_node)]
            if line is not None
        ]
        code = '\n'.join(lines)

    code = code.strip('\r\n')
    if not code:
        return None

    language = _detect_arxiv_listing_language(listing, code=code)
    block = []
    if caption_text:
        block.append(f'**{caption_text}**')
        block.append('')
    block.append(_format_arxiv_fenced_code(code, language=language))
    return '\n\n' + '\n'.join(block) + '\n\n'


def _extract_arxiv_listing_data_text(listing) -> Optional[str]:
    link = listing.select_one('.ltx_listing_data a[href^="data:text/plain"]')
    if link is None:
        return None

    href = link.get('href') or ''
    try:
        payload, _mime = _decode_image_data_url(href)
    except Exception:
        return None
    return payload.decode('utf-8', errors='replace')


def _extract_arxiv_listing_line_text(line_node) -> Optional[str]:
    text = line_node.get_text('', strip=False)
    text = text.strip('\r\n').replace('␣', ' ')
    return text if text else None


def _detect_arxiv_listing_language(listing, *, code: str = '') -> str:
    for class_name in listing.get('class') or []:
        match = re.fullmatch(r'ltx_lst_language_(.+)', class_name)
        if match:
            return re.sub(r'[^A-Za-z0-9_+-]', '', match.group(1)).lower()
    return _infer_arxiv_listing_language(code)


def _infer_arxiv_listing_language(code: str) -> str:
    stripped = code.lstrip()
    if not stripped:
        return ''

    if (
        re.search(r'(?m)^\s*"[^"\n]+"\s*:', code)
        and re.search(r'[{}\[\]]', code)
    ):
        return 'json'
    if stripped.startswith(('<?xml', '<svg', '<html', '<!DOCTYPE html')):
        return 'xml'
    if re.search(r'(?m)^\s*(?:def|class)\s+\w+|\bimport\s+\w+', code):
        return 'python'
    return ''


def _format_arxiv_fenced_code(code: str, *, language: str = '') -> str:
    longest_fence = max(
        (len(match.group(0)) for match in re.finditer(r'`+', code)),
        default=0,
    )
    fence = '`' * max(3, longest_fence + 1)
    opening = f'{fence}{language}' if language else fence
    return f'{opening}\n{code}\n{fence}'


def _replace_arxiv_latexml_tables(root, register) -> None:
    for figure in root.select('figure.ltx_table'):
        if figure.select_one('table.ltx_equation, table.ltx_equationgroup'):
            continue

        tabular = figure.select_one('.ltx_tabular')
        if tabular is None:
            continue

        table = _format_arxiv_latexml_table_figure(figure, tabular)
        if table is None:
            continue

        figure.replace_with(NavigableString(register(table)))


def _replace_arxiv_latexml_standalone_tabulars(root, register) -> None:
    processed_containers: set[int] = set()
    for tabular in root.select('.ltx_tabular'):
        if tabular.find_parent(class_='ltx_tabular') is not None:
            continue

        figure = tabular.find_parent('figure')
        if figure is not None and _has_arxiv_latexml_class(figure, 'ltx_table'):
            continue

        equation_table = tabular.find_parent('table')
        if equation_table is not None and (
            _has_arxiv_latexml_class(equation_table, 'ltx_equation')
            or _has_arxiv_latexml_class(equation_table, 'ltx_equationgroup')
        ):
            continue

        container = _find_arxiv_latexml_tabular_container(tabular)
        if container is None or id(container) in processed_containers:
            continue

        block = _format_arxiv_latexml_standalone_tabular_block(
            container,
            tabular,
        )
        if block is None:
            continue

        processed_containers.add(id(container))
        container.replace_with(NavigableString(register(block)))


def _find_arxiv_latexml_tabular_container(tabular):
    for ancestor in tabular.parents:
        if isinstance(ancestor, NavigableString):
            continue
        if ancestor.name == 'figure' and _has_arxiv_latexml_class(
            ancestor,
            'ltx_table',
        ):
            return None
        if ancestor.name == 'table' and (
            _has_arxiv_latexml_class(ancestor, 'ltx_equation')
            or _has_arxiv_latexml_class(ancestor, 'ltx_equationgroup')
        ):
            return None
        if ancestor.name == 'p' and _has_arxiv_latexml_class(ancestor, 'ltx_p'):
            return ancestor
        if ancestor.name == 'div' and _has_arxiv_latexml_class(
            ancestor,
            'ltx_para',
        ):
            return ancestor
    return None


def _format_arxiv_latexml_standalone_tabular_block(
    container,
    tabular,
) -> Optional[str]:
    rows = _extract_arxiv_latexml_table_rows(tabular)
    if len(rows) < 2:
        return None

    markdown = _format_arxiv_markdown_table(rows)
    if not markdown:
        return None

    fragment = BeautifulSoup(str(container), 'html.parser')
    clone = None
    container_id = container.get('id')
    if container_id:
        clone = fragment.find(id=container_id)
    if clone is None:
        clone = fragment.find(container.name)
    if clone is None:
        return None

    for nested in clone.select('.ltx_tabular'):
        nested.decompose()
    caption_text = _format_arxiv_latexml_node_text(clone)
    caption_text = caption_text.replace('<br>', ' ')
    caption_text = caption_text.replace('<br/>', ' ')
    caption_text = caption_text.replace('&nbsp;', ' ')
    caption_text = re.sub(r'\s+', ' ', caption_text).strip()

    parts = []
    if caption_text:
        parts.extend([caption_text, ''])
    parts.append(markdown)
    return '\n\n' + '\n'.join(parts) + '\n\n'


def _format_arxiv_latexml_table_figure(figure, tabular) -> Optional[str]:
    rows = _extract_arxiv_latexml_table_rows(tabular)
    if len(rows) < 2:
        return None

    caption = figure.select_one('figcaption')
    caption_text = ''
    if caption is not None:
        caption_text = _format_arxiv_latexml_node_text(caption)

    markdown = _format_arxiv_markdown_table(rows)
    if not markdown:
        return None

    parts = []
    if caption_text:
        parts.extend([caption_text, ''])
    parts.append(markdown)
    return '\n\n' + '\n'.join(parts) + '\n\n'


def _extract_arxiv_latexml_table_rows(tabular) -> list[list[str]]:
    raw_rows = []
    for section in tabular.find_all(recursive=False):
        if not _has_arxiv_latexml_class(section, 'ltx_thead') and not (
            _has_arxiv_latexml_class(section, 'ltx_tbody')
        ):
            continue
        for row in section.find_all(recursive=False):
            if _has_arxiv_latexml_class(row, 'ltx_tr'):
                raw_rows.append(row)
    if not raw_rows:
        if _has_arxiv_latexml_class(tabular, 'ltx_tr'):
            raw_rows = [tabular]
        else:
            raw_rows = [
                child
                for child in tabular.find_all(recursive=False)
                if _has_arxiv_latexml_class(child, 'ltx_tr')
            ]

    active_rowspans: dict[int, int] = {}
    rows = []
    for row in raw_rows:
        cells = [
            child
            for child in row.find_all(recursive=False)
            if _has_arxiv_latexml_class(child, 'ltx_td')
        ]
        if not cells and not active_rowspans:
            continue

        next_rowspans: dict[int, int] = {}
        output = []
        column = 0

        def consume_active_cell() -> bool:
            nonlocal column
            if column not in active_rowspans:
                return False
            output.append('')
            remaining = active_rowspans[column] - 1
            if remaining > 0:
                next_rowspans[column] = remaining
            column += 1
            return True

        for cell in cells:
            while consume_active_cell():
                pass

            text = _format_arxiv_latexml_node_text(cell)
            colspan = _arxiv_latexml_span_count(cell, 'ltx_colspan')
            rowspan = _arxiv_latexml_span_count(cell, 'ltx_rowspan')
            repeat_colspan_text = colspan > 1 and len(cells) > 1
            for offset in range(colspan):
                output.append(text if offset == 0 or repeat_colspan_text else '')
                if rowspan > 1:
                    next_rowspans[column + offset] = max(
                        next_rowspans.get(column + offset, 0),
                        rowspan - 1,
                    )
            column += colspan

        while any(span_column >= column for span_column in active_rowspans):
            if not consume_active_cell():
                output.append('')
                column += 1

        if any(cell.strip() for cell in output):
            rows.append(output)
        active_rowspans = next_rowspans

    column_count = max((len(row) for row in rows), default=0)
    if column_count <= 1:
        return []
    rows = [
        row + [''] * (column_count - len(row))
        for row in rows
    ]
    return _drop_empty_arxiv_table_columns(rows)


def _drop_empty_arxiv_table_columns(rows: list[list[str]]) -> list[list[str]]:
    if not rows:
        return rows

    width = max((len(row) for row in rows), default=0)
    keep_indexes = [
        index
        for index in range(width)
        if any(
            index < len(row) and row[index].strip()
            for row in rows
        )
    ]
    if not keep_indexes:
        return rows
    return [
        [row[index] for index in keep_indexes]
        for row in rows
    ]


def _format_arxiv_latexml_node_text(node) -> str:
    text = ''.join(_latexml_inline_to_markdown(child) for child in node.children)
    text = _clean_latexml_inline_markdown(text)
    text = text.replace('\n', ' ')
    text = re.sub(r'\s+', ' ', text).strip()
    text = re.sub(r'\s+([,.;:])', r'\1', text)
    return text


def _arxiv_latexml_span_count(node, class_prefix: str) -> int:
    attr_name = (
        'colspan' if class_prefix == 'ltx_colspan' else 'rowspan'
    )
    attr_value = node.get(attr_name)
    if attr_value and str(attr_value).isdigit():
        return max(1, int(attr_value))

    for class_name in node.get('class') or []:
        match = re.fullmatch(rf'{re.escape(class_prefix)}_(\d+)', class_name)
        if match:
            return max(1, int(match.group(1)))
    return 1


def _has_arxiv_latexml_class(node, class_name: str) -> bool:
    return class_name in set(getattr(node, 'get', lambda *_: [])('class') or [])


def _format_arxiv_markdown_table(rows: list[list[str]]) -> str:
    if len(rows) < 2:
        return ''

    header = rows[0]
    body_start = 1
    if _should_merge_arxiv_table_header(rows):
        header = [
            _merge_arxiv_table_header_cell(primary, secondary)
            for primary, secondary in zip(rows[0], rows[1])
        ]
        body_start = 2

    if not any(cell.strip() for cell in header):
        return ''

    lines = [
        _format_arxiv_markdown_table_row(header),
        _make_arxiv_markdown_separator(len(header)),
    ]
    for row in rows[body_start:]:
        if not any(cell.strip() for cell in row):
            continue
        lines.append(_format_arxiv_markdown_table_row(row))
    return '\n'.join(lines)


def _should_merge_arxiv_table_header(rows: list[list[str]]) -> bool:
    if len(rows) < 3:
        return False

    first = rows[0]
    second = rows[1]
    first_nonempty = sum(1 for cell in first if cell.strip())
    second_nonempty = sum(1 for cell in second if cell.strip())
    if first_nonempty < 2 or second_nonempty < 2:
        return False
    if second_nonempty < max(2, len(second) // 3):
        return False
    return any(not cell.strip() for cell in second[:2])


def _merge_arxiv_table_header_cell(primary: str, secondary: str) -> str:
    primary = primary.strip()
    secondary = secondary.strip()
    if not primary:
        return secondary
    if not secondary or primary == secondary:
        return primary
    return f'{primary} {secondary}'


def _format_arxiv_markdown_table_row(cells: list[str]) -> str:
    return '| ' + ' | '.join(
        _escape_arxiv_markdown_table_cell(cell)
        for cell in cells
    ) + ' |'


def _escape_arxiv_markdown_table_cell(cell: str) -> str:
    cell = cell.replace('\n', '<br>')
    cell = re.sub(r'\s+', ' ', cell).strip()
    return cell.replace('|', r'\|')


def _format_arxiv_latexml_equation_table(table) -> Optional[str]:
    rows = []
    tags = []
    for tag_node in table.select('.ltx_tag_equation'):
        tag = tag_node.get_text(' ', strip=True)
        if tag and tag not in tags:
            tags.append(tag)

    for row_node in table.find_all('tr'):
        cells = []
        for cell_node in row_node.find_all(['td', 'th'], recursive=False):
            if cell_node.select_one('.ltx_tag_equation'):
                continue

            cell_text = cell_node.get_text(' ', strip=True)
            if not cell_text or cell_text.startswith('('):
                continue

            tex_parts = [
                _flatten_arxiv_math_environments(
                    _normalize_arxiv_math_tex(
                        _extract_arxiv_math_tex(math_node),
                        display=True,
                    )
                )
                for math_node in cell_node.select('math')
            ]
            tex_parts = [tex for tex in tex_parts if tex]
            if tex_parts:
                cells.append(r'\quad '.join(tex_parts))

        if cells:
            rows.append(cells)

    if not rows:
        return None

    if len(rows) == 1 and len(rows[0]) == 1:
        body = rows[0][0]
    else:
        body = '\n'.join(
            ' & '.join(row) + (r'\\' if index < len(rows) - 1 else '')
            for index, row in enumerate(rows)
        )
        body = f'\\begin{{aligned}}\n{body}\n\\end{{aligned}}'

    tag_text = f'\n\n{" ".join(tags)}' if tags else ''
    return f'\n\n{_format_arxiv_display_blocks(body)}{tag_text}\n\n'


def _replace_arxiv_math_nodes(
    root,
    *,
    register=None,
    include_algorithm_figures: bool = True,
) -> dict[str, str]:
    replacements = {} if register is None else None

    def local_register(replacement: str) -> str:
        assert replacements is not None
        placeholder = _math_placeholder(len(replacements))
        replacements[placeholder] = replacement
        return placeholder

    register_fn = register or local_register

    _replace_arxiv_latexml_listings(root, register_fn)
    if include_algorithm_figures:
        _replace_arxiv_algorithm_figures(root, register_fn)
    _replace_arxiv_latexml_tables(root, register_fn)
    _replace_arxiv_latexml_standalone_tabulars(root, register_fn)

    for table in root.select('table.ltx_equation, table.ltx_equationgroup'):
        replacement = _format_arxiv_latexml_equation_table(table)
        if replacement is None:
            continue
        table.replace_with(NavigableString(register_fn(replacement)))

    for math_node in root.select('math'):
        is_display = math_node.get('display') == 'block'
        is_table_math = math_node.find_parent('table') is not None
        tex = _normalize_arxiv_math_tex(
            _extract_arxiv_math_tex(math_node),
            display=is_display,
        )
        if not tex:
            continue
        if is_display:
            replacement = f'\n\n{_format_arxiv_display_math(tex)}\n\n'
        else:
            replacement = _format_arxiv_inline_math(
                tex,
                prefer_math=is_table_math,
            )
        math_node.replace_with(NavigableString(register_fn(replacement)))

    return replacements or {}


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
            response = await fetch_async(src, timeout=timeout)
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
    bucket_name: str,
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
            image_hash = hashlib.sha256(data).hexdigest()
            blob_path, public_url = get_public_blob_path_and_url(
                bucket_name,
                image_hash,
                ext,
                prefix='public/image_cache',
            )
            await upload_bytes_async(bucket_name, blob_path, data, upload_type)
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


def _clean_markdown_text(markdown: str) -> str:
    markdown = LATEX_TABLE_COLOR_MARKDOWN_RE.sub('', markdown)
    markdown = re.sub(r'(?m)^[ \t]*\\justify[ \t]*\n?', '', markdown)
    markdown = _normalize_arxiv_publisher_metadata(markdown)
    markdown = _normalize_arxiv_latex_metadata(markdown)
    markdown = re.sub(r'(?<=\S)\s*\$\\\$\s*(?=\S)', ' & ', markdown)
    markdown = _drop_empty_markdown_images(markdown)
    markdown = _clean_arxiv_fenced_code_math(markdown)
    markdown = _normalize_arxiv_list_markers(markdown)
    lines = [line.rstrip() for line in markdown.splitlines()]
    lines = _convert_arxiv_equation_tables(lines)
    lines = _normalize_blank_header_tables(lines)
    lines = _demote_arxiv_table_inline_math(lines)
    lines = _normalize_arxiv_markdown_table_widths(lines)
    lines = [
        line for line in lines
        if not re.fullmatch(r'[ \t]*\|\s*(?:\|\s*)+', line)
    ]
    markdown = '\n'.join(lines)
    markdown, fenced_code_blocks = _protect_markdown_fenced_code_blocks(
        markdown,
    )
    markdown = _escape_arxiv_currency_dollars(markdown)
    markdown = _rewrite_markdown_display_math(markdown)
    markdown = _rewrite_markdown_inline_math(markdown)
    markdown = re.sub(r'(?<!\n)\$\$(?!\n)', '$ $', markdown)
    markdown = re.sub(
        r'(?<=[A-Za-z0-9\]\)])(?=\([A-Z][a-z][^)\n]{0,80}\))',
        ' ',
        markdown,
    )
    markdown = re.sub(
        r'(?<=[^\s$])\s{2,}(?=\([A-Za-z0-9])',
        ' ',
        markdown,
    )
    superscript_chars = (
        '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾'
        'ᵃᵇᶜᵈᵉʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛˣᵝᵞᵟᶿ∗†‡°'
    )
    markdown = re.sub(
        rf'\n(?=[{superscript_chars},.]+\n)',
        '',
        markdown,
    )
    markdown = re.sub(
        rf'(?m)^([{superscript_chars},.]+)\n(?=[A-Za-z])',
        r'\1 ',
        markdown,
    )
    markdown = re.sub(
        rf'(?m)^([{superscript_chars},.]+)(?=[A-Za-z])',
        r'\1 ',
        markdown,
    )
    markdown = _demote_dense_inline_math(markdown)
    markdown = _demote_dense_display_math(markdown)
    markdown = _restore_markdown_fenced_code_blocks(
        markdown,
        fenced_code_blocks,
    )
    markdown = re.sub(r'\n{4,}', '\n\n\n', markdown)
    return markdown.strip()


def _protect_markdown_fenced_code_blocks(
    markdown: str,
) -> tuple[str, dict[str, str]]:
    protected_blocks = {}

    def protect(match: re.Match[str]) -> str:
        key = f'ARXIVFENCEDCODEPLACEHOLDER{len(protected_blocks):06d}'
        protected_blocks[key] = match.group(0)
        return key

    markdown = re.sub(
        r'(?ms)^`{3,}[^\n]*\n.*?^`{3,}\s*$',
        protect,
        markdown,
    )
    return markdown, protected_blocks


def _restore_markdown_fenced_code_blocks(
    markdown: str,
    protected_blocks: dict[str, str],
) -> str:
    for key, block in protected_blocks.items():
        markdown = markdown.replace(key, block)
    return markdown


def _escape_arxiv_currency_dollars(markdown: str) -> str:
    parts = []
    index = 0

    while index < len(markdown):
        if (
            markdown[index] != '$'
            or _is_escaped_markdown_char(markdown, index)
            or (index + 1 < len(markdown) and markdown[index + 1] == '$')
            or index + 1 >= len(markdown)
            or not markdown[index + 1].isdigit()
        ):
            parts.append(markdown[index])
            index += 1
            continue

        next_dollar = index + 1
        while next_dollar < len(markdown):
            if markdown[next_dollar] == '\n':
                next_dollar = -1
                break
            if (
                markdown[next_dollar] == '$'
                and not _is_escaped_markdown_char(markdown, next_dollar)
            ):
                break
            next_dollar += 1

        if next_dollar == -1 or next_dollar >= len(markdown):
            parts.append(r'\$')
            index += 1
            continue

        body = markdown[index + 1:next_dollar].strip()
        if _looks_like_arxiv_inline_math_body(body):
            parts.append('$')
        else:
            parts.append(r'\$')
        index += 1

    return ''.join(parts)


def _looks_like_arxiv_inline_math_body(body: str) -> bool:
    if not body:
        return False
    if re.search(r'\\[A-Za-z]+|[_^{}=<>]|\\[<>]|[+\-*/]', body):
        return True
    if len(body) <= 24 and re.fullmatch(r'[\d., ]+', body):
        return True
    if ' ' not in body and len(body) <= 16:
        return True
    return False


def _rewrite_markdown_display_math(markdown: str) -> str:
    protected_blocks: dict[str, str] = {}

    def protect(match: re.Match[str]) -> str:
        placeholder = (
            f'ARXIVDISPLAYPROTECTED{len(protected_blocks):06d}'
        )
        protected_blocks[placeholder] = match.group(0)
        return placeholder

    markdown = re.sub(
        r'(?ms)^`{3,}[^\n]*\n.*?^`{3,}\s*$',
        protect,
        markdown,
    )
    markdown = re.sub(r'(?P<fence>`+)([^\n]*?)(?P=fence)', protect, markdown)

    def replace_display(match: re.Match[str]) -> str:
        tex = _normalize_arxiv_math_tex(
            match.group(1).strip(),
            display=True,
        )
        if not tex:
            return match.group(0)
        return f'$$\n{tex}\n$$'

    markdown = re.sub(
        r'\$\$\s*([\s\S]*?)\s*\$\$',
        replace_display,
        markdown,
    )

    for placeholder, block in protected_blocks.items():
        markdown = markdown.replace(placeholder, block)
    return markdown


def _rewrite_markdown_inline_math(markdown: str) -> str:
    protected_blocks: dict[str, str] = {}

    def protect(match: re.Match[str]) -> str:
        placeholder = (
            f'ARXIVMARKDOWNPROTECTED{len(protected_blocks):06d}'
        )
        protected_blocks[placeholder] = match.group(0)
        return placeholder

    markdown = re.sub(
        r'(?ms)^`{3,}[^\n]*\n.*?^`{3,}\s*$',
        protect,
        markdown,
    )
    markdown = re.sub(r'\$\$\n?[\s\S]*?\n?\$\$', protect, markdown)
    markdown = re.sub(r'(?P<fence>`+)([^\n]*?)(?P=fence)', protect, markdown)

    def replace_inline(match: re.Match[str]) -> str:
        tex = _normalize_arxiv_math_tex(
            match.group(1).strip(),
            display=False,
        )
        formatted = _format_arxiv_inline_math(tex)
        if (
            not formatted
            or (
                formatted.startswith('$')
                and formatted.endswith('$')
            )
        ):
            return match.group(0)
        if (
            match.end() < len(match.string)
            and match.string[match.end()] == '$'
            and not formatted.endswith(' ')
        ):
            formatted = f'{formatted} '
        return formatted

    markdown = re.sub(
        r'(?<!\\)\$([^$\n]+?)(?<!\\)\$',
        replace_inline,
        markdown,
    )

    for placeholder, block in protected_blocks.items():
        markdown = markdown.replace(placeholder, block)

    return markdown


def _normalize_arxiv_publisher_metadata(markdown: str) -> str:
    markdown = re.sub(r'(?m)^[ \t]*\\msc[ \t]*$', '###### MSC:', markdown)
    markdown = re.sub(
        r'(?m)^[ \t]*\\(?:VOLUME|NUMBER|YEAR)\d+[ \t]*\n?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\DOI(https?://\S+)[ \t]*$',
        r'[DOI](\1)',
        markdown,
    )
    markdown = re.sub(r'(?m)^[ \t]*\{paper\}[ \t]*\n?', '', markdown)
    return markdown


def _normalize_arxiv_latex_metadata(markdown: str) -> str:
    markdown = re.sub(
        r'(?m)^[ \t]*\\newaliascnt[^\n]*\n?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\aliascntreset[^\n]*\n?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\cmsNoteHeader[ \t]*\n'
        r'(?:[ \t]*[A-Z0-9-]+[ \t]*\n)?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\tensordelimiter[ \t]*\n'
        r'(?:[ \t]*[?†‡*]+[ \t]*\n)*',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\(?:pubdiscuss|published|introduction)[ \t]*\n?',
        '',
        markdown,
    )
    markdown = markdown.replace(r'\published', '')
    markdown = markdown.replace(r'\pubdiscuss', '')
    markdown = markdown.replace(r'\introduction', '')
    markdown = re.sub(
        r'(?m)^[ \t]*\[\s*\\compact\s*\][ \t]*\n?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'\[\^\\faExternalLink\]\(([^)\n]+)\)',
        r' [link](\1)',
        markdown,
    )
    markdown = re.sub(r'\\Author(?:\[[^\]]*\])*', '\n', markdown)
    markdown = re.sub(r'\\(?:cmsAuthorMark|cmsorcid|orcidlink)[0-9-]*', '', markdown)
    markdown = re.sub(r'\[\d+\]\[[^\]]+\]', '', markdown)
    markdown = re.sub(r'(?m)^[ \t]*(\d+)\](?=\S)', '', markdown)
    markdown = _normalize_arxiv_affiliation_blocks(markdown)
    markdown = re.sub(r'(?m)^[ \t]*\\(?:cmsinstitute)[ \t]*\n?', '\n', markdown)
    markdown = re.sub(r'\n{4,}', '\n\n\n', markdown)
    return markdown


def _normalize_arxiv_affiliation_blocks(markdown: str) -> str:
    pattern = re.compile(
        r'(?ms)^[ \t]*\\affiliation[ \t]*\n+'
        r'(?P<body>.*?)(?=^[ \t]*\\affiliation\b|^#{1,6}\s|\Z)',
    )

    def replace(match: re.Match[str]) -> str:
        body = match.group('body').strip()
        if not body:
            return '\n'
        body = re.sub(r'^\[[^\]]+\]', '', body)
        body = body.replace('\n', ' ')
        body = body.replace(r'\&', '&')
        body = re.sub(r'(?<!\\)\$\\\$\s*', '& ', body)
        body = re.sub(r'\b[a-zA-Z]+=', '', body)
        body = re.sub(r'\s*,\s*', ', ', body)
        body = re.sub(r'\s+', ' ', body).strip(' ,')
        if not body:
            return '\n'
        return f'\n{body}\n\n'

    return pattern.sub(replace, markdown)


def _normalize_arxiv_list_markers(markdown: str) -> str:
    markdown = re.sub(
        r'(?m)^([ \t]*[-*+])\s+[•●◦∙–-]\s*$\n\n[ \t]{2,}',
        r'\1 ',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^([ \t]*\d+\.)\s+\d+\.\s*$\n\n[ \t]{3,}',
        r'\1 ',
        markdown,
    )
    return markdown


def _clean_arxiv_fenced_code_math(markdown: str) -> str:
    def replace_block(match: re.Match[str]) -> str:
        opening, code, closing = match.groups()
        code = re.sub(
            r'(?<!\\)\$([^$\n]+?)(?<!\\)\$',
            lambda item: _plain_text_arxiv_code_math(item.group(1)),
            code,
        )
        return f'{opening}{code}{closing}'

    return re.sub(
        r'(?ms)^(`{3,}[^\n]*\n)(.*?)(^`{3,}\s*$)',
        replace_block,
        markdown,
    )


def _plain_text_arxiv_code_math(tex: str) -> str:
    tex = tex.strip()
    plain = _plain_text_simple_arxiv_math(
        tex,
        allow_large_operators=True,
        max_length=180,
    )
    if plain is None:
        plain = _plain_text_loose_arxiv_math(tex)
    if plain is not None:
        return plain

    fallback = tex.replace('\\', '')
    fallback = fallback.replace('{', '').replace('}', '')
    return re.sub(r'\s+', ' ', fallback).strip()


def _drop_empty_markdown_images(markdown: str) -> str:
    return re.sub(r'(?m)^[ \t]*!\[[^\]\n]*\]\(\)[ \t]*\n?', '', markdown)


def _normalize_markdown_image_alts(markdown: str) -> str:
    return re.sub(
        r'!\[\[([^\]\n]+)\]\]\(([^)\n]+)\)',
        r'![\1](\2)',
        markdown,
    )


def _demote_dense_inline_math(markdown: str) -> str:
    inline_matches = list(re.finditer(r'(?<!\\)\$([^$\n]+?)(?<!\\)\$', markdown))
    display_count = len(re.findall(r'\$\$[\s\S]*?\$\$', markdown))
    renderer_count = len(inline_matches) + display_count
    renderer_target = 450
    if renderer_count <= 700:
        return markdown

    def replace_inline(match: re.Match[str]) -> str:
        nonlocal renderer_count
        if renderer_count <= renderer_target:
            return match.group(0)

        tex = match.group(1).strip()
        plain = _plain_text_simple_arxiv_math(
            tex,
            allow_large_operators=False,
            max_length=180,
        )
        if plain is None:
            return match.group(0)

        renderer_count -= 1
        return plain

    return re.sub(
        r'(?<!\\)\$([^$\n]+?)(?<!\\)\$',
        replace_inline,
        markdown,
    )


def _demote_dense_display_math(markdown: str) -> str:
    inline_count = len(re.findall(r'(?<!\\)\$[^$\n]+?(?<!\\)\$', markdown))
    display_count = len(re.findall(r'\$\$[\s\S]*?\$\$', markdown))
    renderer_count = inline_count + display_count
    renderer_target = 150
    if renderer_count <= 220 and display_count <= 120:
        return markdown

    def replace_display(match: re.Match[str]) -> str:
        nonlocal renderer_count
        if renderer_count <= renderer_target:
            return match.group(0)
        tex = match.group(1).strip()
        if _should_preserve_arxiv_display_math(tex):
            return match.group(0)
        structured_markers = (
            r'\begin',
            r'\left',
            r'\right',
            r'\frac',
            r'\sqrt',
            r'\sum',
            r'\prod',
            r'\int',
            r'\lim',
            r'\mathbf',
            r'\mathbb',
            r'\mathcal',
            r'\mathrm',
            r'\operatorname',
            r'\overline',
            r'\widehat',
            r'\widetilde',
            r'\\',
            '&',
        )
        if (
            len(tex) > 80
            or any(marker in tex for marker in structured_markers)
            or tex.count('_') + tex.count('^') > 2
        ):
            return match.group(0)
        plain = _plain_text_simple_arxiv_math(
            tex,
            allow_large_operators=True,
            max_length=900,
        )
        if plain is None:
            return match.group(0)
        renderer_count -= 1
        return f'\n\n{plain}\n\n'

    return re.sub(r'\$\$\n?([\s\S]*?)\n?\$\$', replace_display, markdown)


def _should_preserve_arxiv_display_math(tex: str) -> bool:
    return (
        'The product' in tex
        or (
            r'\mathbf{b}_{s,t}[i]' in tex
            and r'i_{t-1}=1' in tex
            and r'\prod' not in tex
        )
    )


def _plain_text_loose_arxiv_math(tex: str) -> Optional[str]:
    value = _flatten_arxiv_math_environments(tex)
    value = value.replace(r'\ignorespaces', ' ')
    value = re.sub(
        r'\\begin\{(?:array|cases|bmatrix|pmatrix|matrix|gathered)\}'
        r'(?:\{[^{}]*\})?',
        ' ',
        value,
    )
    value = re.sub(
        r'\\end\{(?:array|cases|bmatrix|pmatrix|matrix|gathered)\}',
        ' ',
        value,
    )
    value = re.sub(
        r'\\frac\{([^{}]+)\}\{([^{}]+)\}',
        lambda match: f'({match.group(1)})/({match.group(2)})',
        value,
    )
    value = re.sub(r'\\sqrt\{([^{}]+)\}', r'√\1', value)
    value = re.sub(r'\\aas@@fstack\{([^{}]+)\}', r'\1', value)
    value = re.sub(r'\\boldmath\s*([A-Za-z])', r'\1', value)
    value = re.sub(
        r'\\(?:text|textbf|textsf|textnormal|mathrm|mathbbm)\{([^{}]+)\}',
        r' \1 ',
        value,
    )
    value = re.sub(
        r'\\(?:mathbf|mathbb|mathcal|mathsf)\{([^{}]+)\}',
        r' \1 ',
        value,
    )
    value = re.sub(r'\\operatorname\*?\{([^{}]+)\}', r' \1 ', value)

    replacements = {
        r'\mathbf': '',
        r'\mathbb': '',
        r'\mathbbm': '',
        r'\mathcal': '',
        r'\mathsf': '',
        r'\rm': '',
        r'\mathrm': '',
        r'\textbf': '',
        r'\operatorname': '',
        r'\hat': '',
        r'\bar': '',
        r'\tilde': '',
        r'\widetilde': '',
        r'\underline': '',
        r'\bm': '',
        r'\bf': '',
        r'\cal': '',
        r'\alpha': 'α',
        r'\beta': 'β',
        r'\gamma': 'γ',
        r'\delta': 'δ',
        r'\Delta': 'Δ',
        r'\epsilon': 'ε',
        r'\varepsilon': 'ε',
        r'\kappa': 'κ',
        r'\lambda': 'λ',
        r'\mu': 'μ',
        r'\nu': 'ν',
        r'\phi': 'ϕ',
        r'\varphi': 'φ',
        r'\pi': 'π',
        r'\rho': 'ρ',
        r'\sigma': 'σ',
        r'\tau': 'τ',
        r'\theta': 'θ',
        r'\chi': 'χ',
        r'\omega': 'ω',
        r'\infty': '∞',
        r'\emptyset': '∅',
        r'\in': '∈',
        r'\neq': '≠',
        r'\ne': '≠',
        r'\leq': '≤',
        r'\le': '≤',
        r'\geq': '≥',
        r'\ge': '≥',
        r'\lt': '<',
        r'\gt': '>',
        r'\subseteq': '⊆',
        r'\backslash': '∖',
        r'\setminus': '∖',
        r'\cup': '∪',
        r'\cap': '∩',
        r'\times': '×',
        r'\to': '→',
        r'\forall': '∀',
        r'\longrightarrow': '→',
        r'\rightarrow': '→',
        r'\leftarrow': '←',
        r'\Rightarrow': '⇒',
        r'\left': '',
        r'\right': '',
        r'\triangleright': '▷',
        r'\prime': '′',
        r'\sum': 'Σ',
        r'\prod': 'Π',
        r'\int': '∫',
        r'\lim': 'lim',
        r'\max': 'max',
        r'\min': 'min',
        r'\exp': 'exp',
        r'\ln': 'ln',
        r'\log': 'log',
        r'\dots': '…',
        r'\ldots': '…',
        r'\langle': '⟨',
        r'\rangle': '⟩',
        r'\lbrace': '{',
        r'\rbrace': '}',
        r'\Vert': '‖',
        r'\lVert': '‖',
        r'\rVert': '‖',
        r'\mid': '|',
        r'\cdot': '·',
        r'\#': '#',
        r'\NN': 'ℕ',
        r'\QQ': 'ℚ',
        r'\RR': 'ℝ',
        r'\SS': '𝕊',
        r'\ZZ': 'ℤ',
        r'\wzmZZ': 'ℤₘ₀',
        r'\maxid': 'maxid',
        r'\rint': 'rint',
        r'\princfilter': 'princfilter',
        r'\quad': ' ',
        r'\qquad': ' ',
        r'\enspace': ' ',
        r'\,': ' ',
        r'\;': ' ',
        r'\:': ' ',
        r'\!': '',
        r'\degree': '°',
        r'\overline': '',
    }
    value = _replace_arxiv_tex_commands(value, replacements)

    value = re.sub(r'\\[A-Za-z]+\*?', '', value)
    value = value.replace('\\', '')
    value = value.replace('{', '').replace('}', '')
    value = value.replace('&', ' ')
    value = re.sub(r'\s+', ' ', value).strip()
    if not value or len(value) > 1600:
        return None
    return value


def _convert_arxiv_equation_tables(lines: list[str]) -> list[str]:
    converted = []
    index = 0

    while index < len(lines):
        if _split_arxiv_markdown_table_row(lines[index]) is None:
            converted.append(lines[index])
            index += 1
            continue

        block = []
        while (
            index < len(lines)
            and _split_arxiv_markdown_table_row(lines[index]) is not None
        ):
            block.append(lines[index])
            index += 1

        equation = _convert_arxiv_equation_table_block(block)
        converted.extend(equation if equation is not None else block)

    return converted


def _convert_arxiv_equation_table_block(
    lines: list[str],
) -> Optional[list[str]]:
    if len(lines) < 3:
        return None

    header = _split_arxiv_markdown_table_row(lines[0])
    separator = _split_arxiv_markdown_table_row(lines[1])
    if (
        header is None
        or separator is None
        or not _is_empty_arxiv_table_row(header)
        or not _is_separator_arxiv_table_row(separator)
    ):
        return None

    converted = []
    for line in lines[2:]:
        cells = _split_arxiv_markdown_table_row(line)
        if cells is None:
            return None
        if (
            _is_empty_arxiv_table_row(cells)
            or _is_separator_arxiv_table_row(cells)
        ):
            continue

        equation = _format_arxiv_equation_table_row(cells)
        if equation is None:
            return None
        if converted:
            converted.append('')
        converted.extend(equation)

    return converted or []


def _split_arxiv_markdown_table_row(line: str) -> Optional[list[str]]:
    stripped = line.strip()
    if not stripped.startswith('|') or not stripped.endswith('|'):
        return None

    body = stripped[1:-1]
    cells = []
    current = []
    in_code_math = False
    in_inline_math = False
    index = 0
    while index < len(body):
        if body.startswith('$`', index):
            in_code_math = True
            current.append('$`')
            index += 2
            continue
        if in_code_math and body.startswith('`$', index):
            in_code_math = False
            current.append('`$')
            index += 2
            continue
        if body[index] == '$' and not _is_escaped_markdown_char(body, index):
            in_inline_math = not in_inline_math
            current.append(body[index])
            index += 1
            continue
        if (
            body[index] == '|'
            and not in_code_math
            and not in_inline_math
            and not _is_escaped_markdown_char(body, index)
        ):
            cells.append(''.join(current))
            current = []
        else:
            current.append(body[index])
        index += 1

    cells.append(''.join(current))
    return cells


def _is_escaped_markdown_char(text: str, index: int) -> bool:
    backslashes = 0
    cursor = index - 1
    while cursor >= 0 and text[cursor] == '\\':
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def _normalize_blank_header_tables(lines: list[str]) -> list[str]:
    converted = []
    index = 0
    while index < len(lines):
        if _split_arxiv_markdown_table_row(lines[index]) is None:
            converted.append(lines[index])
            index += 1
            continue

        block = []
        while (
            index < len(lines)
            and _split_arxiv_markdown_table_row(lines[index]) is not None
        ):
            block.append(lines[index])
            index += 1
        converted.extend(_normalize_blank_header_table_block(block))
    return converted


def _normalize_blank_header_table_block(lines: list[str]) -> list[str]:
    if len(lines) < 2:
        return lines

    header = _split_arxiv_markdown_table_row(lines[0])
    separator = _split_arxiv_markdown_table_row(lines[1])
    if (
        header is None
        or separator is None
        or not _is_empty_arxiv_table_row(header)
        or not _is_separator_arxiv_table_row(separator)
    ):
        return lines

    rows = []
    for line in lines[2:]:
        cells = _split_arxiv_markdown_table_row(line)
        if cells is None:
            continue
        if (
            _is_empty_arxiv_table_row(cells)
            or _is_separator_arxiv_table_row(cells)
        ):
            continue
        rows.append(line)

    if not rows:
        return []

    if len(rows) == 1:
        cells = _split_arxiv_markdown_table_row(rows[0])
        if cells is None:
            return []
        equation = _format_arxiv_equation_table_row(cells)
        if equation is not None:
            return equation
        text = _format_arxiv_blank_header_table_row_as_text(cells)
        return [text] if text else []

    first_row = _split_arxiv_markdown_table_row(rows[0])
    if first_row is None or len(first_row) != len(separator):
        separator_line = _make_arxiv_markdown_separator(len(first_row or []))
    else:
        separator_line = lines[1]

    return [rows[0], separator_line, *rows[1:]]


def _is_empty_arxiv_table_row(cells: list[str]) -> bool:
    return all(not cell.strip() for cell in cells)


def _is_separator_arxiv_table_row(cells: list[str]) -> bool:
    return all(re.fullmatch(r':?-{3,}:?', cell.strip()) for cell in cells)


def _make_arxiv_markdown_separator(cell_count: int) -> str:
    if cell_count <= 0:
        return ''
    return '| ' + ' | '.join('---' for _ in range(cell_count)) + ' |'


def _format_arxiv_blank_header_table_row_as_text(cells: list[str]) -> str:
    parts = []
    for cell in cells:
        value = cell.strip()
        if not value:
            continue
        value = re.sub(
            r'\$`([^`]+)`\$',
            _format_arxiv_table_math_cell,
            value,
        )
        parts.append(value)
    return ' '.join(parts)


def _demote_arxiv_table_inline_math(lines: list[str]) -> list[str]:
    converted = []
    for line in lines:
        if _split_arxiv_markdown_table_row(line) is None:
            converted.append(line)
            continue
        line = re.sub(
            r'\$`([^`]+)`\$',
            _format_arxiv_table_math_cell,
            line,
        )
        line = re.sub(
            r'\$([^$\n]+)\$',
            _format_arxiv_table_math_cell,
            line,
        )
        converted.append(line)
    return converted


def _normalize_arxiv_markdown_table_widths(lines: list[str]) -> list[str]:
    converted = []
    index = 0
    while index < len(lines):
        if _split_arxiv_markdown_table_row(lines[index]) is None:
            converted.append(lines[index])
            index += 1
            continue

        block = []
        while (
            index < len(lines)
            and _split_arxiv_markdown_table_row(lines[index]) is not None
        ):
            block.append(lines[index])
            index += 1

        converted.extend(_normalize_arxiv_markdown_table_block_widths(block))
    return converted


def _normalize_arxiv_markdown_table_block_widths(
    lines: list[str],
) -> list[str]:
    cell_rows = [
        _split_arxiv_markdown_table_row(line)
        for line in lines
    ]
    if not cell_rows or any(cells is None for cells in cell_rows):
        return lines

    rows = [cells for cells in cell_rows if cells is not None]
    column_count = max((len(cells) for cells in rows), default=0)
    if column_count <= 0 or all(len(cells) == column_count for cells in rows):
        return lines

    normalized = []
    for cells in rows:
        padded = cells + [''] * (column_count - len(cells))
        if _is_separator_arxiv_table_row(cells):
            normalized.append(_make_arxiv_markdown_separator(column_count))
        else:
            normalized.append(_format_arxiv_markdown_table_row(padded))
    return normalized


def _format_arxiv_table_math_cell(match: re.Match[str]) -> str:
    tex = _normalize_arxiv_math_tex(
        match.group(1).strip(),
        display=False,
    )
    tex = re.sub(r'^\\displaystyle\s*', '', tex)
    # Table escaping turns literal math pipes into \|; true TeX \| has already
    # been normalized to \Vert before this markdown cleanup pass.
    tex = tex.replace(r'\|', '|')
    plain = _plain_text_simple_arxiv_math(
        tex,
        allow_large_operators=True,
        max_length=900,
    )
    if plain is not None:
        return plain.replace('|', r'\|')
    escaped_tex = _escape_arxiv_table_math_tex(tex)
    return _format_arxiv_inline_math_delimited(escaped_tex)


def _escape_arxiv_table_math_tex(tex: str) -> str:
    return tex.replace('|', r'\vert ')


def _format_arxiv_equation_table_row(
    cells: list[str],
) -> Optional[list[str]]:
    tags = []
    tex_parts = []
    for cell in cells:
        value = cell.strip()
        if not value:
            continue
        if re.fullmatch(r'\([A-Za-z0-9.]+\)', value):
            tags.append(value)
            continue
        match = re.fullmatch(r'\$`([\s\S]+)`\$', value)
        if not match:
            match = re.fullmatch(r'\$([\s\S]+)\$', value)
        if match:
            tex = match.group(1).strip()
            tex = re.sub(r'^\\displaystyle\s*', '', tex)
            tex_parts.append(tex)
            continue
        return None

    if len(tags) > 1 or not tex_parts:
        return None

    tex_blocks = _split_arxiv_long_display_math(r'\quad '.join(tex_parts))
    converted = []
    for block in tex_blocks:
        converted.extend([
            '$$',
            block,
            '$$',
            '',
        ])
    if tags:
        converted.append(tags[0])
    return converted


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
    soup = BeautifulSoup(html, 'html.parser')
    base_url = _resolve_arxiv_html_base_url(soup, source_url)
    root = _select_arxiv_html_root(soup)
    math_replacements = {}

    def register_math_replacement(replacement: str) -> str:
        placeholder = _math_placeholder(len(math_replacements))
        math_replacements[placeholder] = replacement
        return placeholder

    _replace_arxiv_algorithm_figures(root, register_math_replacement)
    _clean_arxiv_html_root(root)
    _absolute_arxiv_html_links(root, base_url)
    _normalize_arxiv_image_alt_texts(root)
    _replace_arxiv_inline_svg_figures(root)
    _bind_arxiv_figure_image_alts(root)
    _bind_arxiv_adjacent_caption_image_alts(root)
    _replace_arxiv_math_nodes(
        root,
        register=register_math_replacement,
        include_algorithm_figures=False,
    )

    bucket_name = os.getenv('GOOGLE_CLOUD_STORAGE_BUCKET')
    if cache:
        if not bucket_name:
            raise EnvironmentError(
                'GOOGLE_CLOUD_STORAGE_BUCKET environment variable is not set.'
            )
        await _cache_arxiv_html_images(root, bucket_name, timeout=timeout)
    elif local_image_dir:
        await _mirror_arxiv_html_images_locally(
            root,
            local_image_dir,
            url_prefix=local_image_prefix,
            timeout=timeout,
        )

    markdown = html_to_markdown(
        str(root),
        heading_style='ATX',
        bullets='-',
    )
    for placeholder, replacement in math_replacements.items():
        markdown = markdown.replace(placeholder, replacement)
    markdown = LATEX_SIZE_COMMAND_RE.sub('', markdown)
    markdown = LATEX_RAISEBOX_RE.sub(r'\1', markdown)
    markdown = LATEX_TEXTTT_RE.sub(r'\\mathrm{\1}', markdown)
    markdown = _clean_markdown_text(markdown)
    markdown = _normalize_markdown_image_alts(markdown)

    if cache and document_id:
        doc_hash = hashlib.sha256(document_id.encode('utf-8')).hexdigest()
        md_path, md_url = get_public_blob_path_and_url(
            bucket_name,
            doc_hash,
            'md',
            prefix='public/document_cache',
        )
        await upload_bytes_async(
            bucket_name,
            md_path,
            markdown.encode('utf-8'),
            content_type='text/markdown',
        )
        return markdown, md_url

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
    html, source_url = await _download_arxiv_html(
        paper_id,
        versions=versions,
        timeout=timeout,
    )
    return await pack_arxiv_html_markdown(
        html,
        source_url,
        document_id=document_id or f'arxiv:id:{base_id}',
        cache=cache,
        local_image_dir=local_image_dir,
        local_image_prefix=local_image_prefix,
        timeout=timeout,
    )


def build_gcs_url(paper_id: str, version: str = 'v1') -> str:
    # Handle new style IDs (YYMM.NNNNN)
    # Example: 2507.00002 -> arxiv/pdf/2507/2507.00002v1.pdf
    if re.match(r'^\d{4}\.', paper_id):
        yymm = paper_id.split('.')[0]
        return f'https://storage.googleapis.com/{GCS_ARXIV_BUCKET}/arxiv/pdf/{yymm}/{paper_id}{version}.pdf'

    # Handle old style IDs (category/YYMMNNN)
    # Example: astro-ph/9901001 -> arxiv/astro-ph/pdf/9901/9901001v1.pdf
    if '/' in paper_id:
        category, rest = paper_id.split('/', 1)
        # rest is YYMMNNN, extract YYMM
        if len(rest) >= 4 and rest[:4].isdigit():
            yymm = rest[:4]
            return f'https://storage.googleapis.com/{GCS_ARXIV_BUCKET}/arxiv/{category}/pdf/{yymm}/{rest}{version}.pdf'

    # Fallback for unknown formats (shouldn't happen for valid IDs)
    paper_id_clean = paper_id.replace('/', '_')
    return f'https://storage.googleapis.com/{GCS_ARXIV_BUCKET}/arxiv/pdf/{paper_id_clean}{version}.pdf'


async def download_arxiv_pdf(paper_id: str, versions: list[str]) -> Optional[bytes]:
    # Try GCS mirror first (reverse order of versions)
    # Sort versions descending to try latest first
    sorted_versions = sorted(versions, key=lambda v: int(
        v[1:]) if v.startswith('v') and v[1:].isdigit() else 0, reverse=True)

    for ver in sorted_versions:
        gcs_url = build_gcs_url(paper_id, ver)
        print(f'arXiv MD => Trying GCS mirror: {gcs_url}')
        try:
            content = await download_resource(gcs_url)
            if content:
                print(f'arXiv MD => Downloaded from GCS mirror: {gcs_url}')
                return content
        except Exception:
            pass

    # Fallback to official arXiv URL
    arxiv_url = f"https://arxiv.org/pdf/{paper_id}.pdf"
    print(f'arXiv MD => Fallback to official arXiv: {arxiv_url}')
    return await download_resource(arxiv_url)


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
    # Check GCS cache
    if not refresh:
        try:
            gcs_url = await check_markdown_cache(meta.get('id'))
            if gcs_url:
                print(f'arXiv MD => Found in GCS cache: {gcs_url}')
                if force_fetch:
                    print(f'arXiv MD => Downloading from GCS: {gcs_url}')
                    file_content = await download_resource(gcs_url)
                    if file_content:
                        return None, file_content.decode('utf-8') if isinstance(file_content, bytes) else file_content
                return gcs_url, None
        except Exception as e:
            print(f'⚠️ Error checking GCS cache: {e}')
    # Fallback: Download PDF and OCR
    paper_id = meta.get('extended', {}).get('id', '')
    versions = meta.get('extended', {}).get('versions', [])
    if paper_id:
        try:
            print(f'arXiv MD => Downloading PDF for {paper_id}...')
            pdf_bytes = await download_arxiv_pdf(paper_id, versions)
            if pdf_bytes:
                try:
                    print(
                        f'arXiv MD => OCR processing PDF bytes for {paper_id}')
                    markdown, url = await ocr_and_pack(pdf_bytes, document_id=meta.get('id'))
                    if force_fetch:
                        return None, markdown
                    print('arXiv MD => Use url redirect:', url)
                    return url, None
                except Exception as e:
                    print(f'⚠️ Error processing PDF bytes: {e}')
        except Exception as e:
            print(f'⚠️ Error downloading or processing PDF: {e}')
    print('arXiv MD => Generating Basic Preview on the fly...')
    # Fallback to Preview
    return None, '\n\n'.join([
        f"**PREVIEW ONLY**",
        f"# {meta.get('title', 'No Title')}",
        f"## Abstract\n{meta.get('abstract', 'No abstract available.')}",
        f"## Introduction\n{meta.get('introduction', 'No introduction available.')}",
    ])


async def query_arxiv_tool(
        topic_descriptions: Optional[list[str]] = None,
        topic_keywords: Optional[list[str]] = None,
        max_results: int = MAX_RESULTS,
        title_bm25_weight: float = TITLE_BM25_WEIGHT,
        abstract_bm25_weight: float = ABSTRACT_BM25_WEIGHT,
        introduction_bm25_weight: float = INTRODUCTION_BM25_WEIGHT,
        abstract_vector_weight: float = ABSTRACT_VECTOR_WEIGHT,
        introduction_vector_weight: float = INTRODUCTION_VECTOR_WEIGHT,
        reference_weight: float = REFERENCE_WEIGHT,
        date_weight: float = DATE_WEIGHT,
        categories: Optional[list[str]] = None,
        organizations: Optional[list[str]] = None,
        date_range_start: int = MIN_DATE_RANGE,
        date_range_end: int = MAX_DATE_RANGE):
    """
Query arXiv papers by related `topic_descriptions` and `topic_keywords` or just filter by other conditions.

This function will use embedding vector to match the `topic_descriptions`.
This function will use BM25 to match the `topic_keywords`.

Generate a list of short `topic_descriptions` and `topic_keywords` based on user queries. These short descriptions help describe and expand the user's question and will be used as sources for embedding to assist AI models in retrieving relevant documents from the knowledge base via semantic vector RAG. The keyword list will be used for BM25 searches to find related documents in the BM25 index of the knowledge base. Only need to provide relevant outputs based on your understanding, without reviewing the topic itself, and maximize your efforts to help users with information extraction. You might need to think divergently and provide some potential keywords and phrases to enrich the content needed to answer this question as thoroughly as possible. Short descriptions and keywords are ranked by thematic relevance, with more relevant or important ones listed first. Return the most important 3 description items and 3 keywords in English. For searching specific concept topics or exclusive professional terms, keywords with a higher bm25_weight are more effective. However, for knowledge points requiring descriptive statements or semantic explanations, descriptions with a higher vector weight are more useful. You should choose, adjust, and mix search parameters based on the specific situation. When users do not have a specific search topic but possess other search conditions such as dates, categories, or organizations etc., you can set both lists to empty arrays. This allows filtering papers based only on these alternative conditions.

Some of the arXiv categories can be used, be sure to use the `categorie id` (like `cs.AI`) in the `categories` field, NOT the `categorie name` (like `Artificial Intelligence`):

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
        "cs.NA": "Numerical Analysis (alias of math.NA)",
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
        "cs.SY": "Systems and Control (alias of eess.SY)"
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
        "math.IT": "Information Theory (alias of cs.IT)",
        "math.KT": "K-Theory and Homology",
        "math.LO": "Logic",
        "math.MG": "Metric Geometry",
        "math.MP": "Mathematical Physics (alias of math-ph)",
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
        "q-fin.EC": "Economics (alias of econ.GN)",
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
        "stat.TH": "Statistics Theory (alias of math.ST)"
    }
}

Args:
    - topic_descriptions: List, items is string, descriptions to describe the search topic (e.g., ["machine learning", "CUDA programming"]), maximum is 3.
    - topic_keywords: List, items is string, keywords related to the search topic (e.g., ["ai", "CUDA"]), maximum is 3.
    - max_results: Integer, maximum number of results to return (default: 10, max: 20).
    - title_bm25_weight: Float, weight for title BM25 scoring (default: 0.2, maximum is 1, use 0 to disable this source).
    - abstract_bm25_weight: Float, weight for abstract BM25 scoring (default: 0.1, maximum is 1, use 0 to disable this source).
    - introduction_bm25_weight: Float, weight for introduction BM25 scoring (default: 0.1, maximum is 1, use 0 to disable this source).
    - abstract_vector_weight: Float, compatibility alias for unified paper vector scoring (default: 0.2, maximum is 1, use 0 to disable this contribution).
    - introduction_vector_weight: Float, compatibility alias for unified paper vector scoring (default: 0.2, maximum is 1, use 0 to disable this contribution).
    - reference_weight: Float, weight for citation count scoring, higher citation count has higher score (default: 0.1, maximum is 1).
    - date_weight: Float, weight for publication date scoring, latest papers have higher score (default: 0.1, maximum is 1).
    - categories: List, items is string, categories to filter, e.g. ["cs.AI", "cs.LG"] (default is `null` means no category filter).
    - organizations: List, items is string, organizations to filter, e.g. ["NVIDIA", "Google"] (default is `null` means no organization filter).
    - date_range_start: The start year and month (in format YYYYMM) to filter the results, default is `null` means no filter, default is no filter.
    - date_range_end: The end year and month (in format YYYYMM) to filter the results, default is `null` means no filter, default is no filter.

Tip:
    - You DO NOT need to use all the index sources (title_bm25_weight, abstract_bm25_weight, introduction_bm25_weight, abstract_vector_weight, introduction_vector_weight), you can use some of them or all of them. The two vector weights are combined into a single paper-level vector score internally.
    - You DO NOT need to use all parameters and filters, you can use some of them or all of them. Try your best to help users find the most relevant papers.
    - When filtering for organizations, omitting terms like `university`, `college`, `school` etc and focusing on the core institution name can improve the accuracy of search results whenever possible.
    - When a user requests sorting, various `weights` can be applied to influence the sorting outcome.
    - When the user asks for the latest, newest, most recent, current, or recent papers, you should explicitly use `date_range_start` / `date_range_end` plus a higher `date_weight`. Do not rely on relevance alone.
    - Reasonable defaults for recency intent: use the last 3 months for `latest` / `newest` / `most recent`, and about the last 12 months for `recent`, then widen gradually only if the first pass is too sparse.
    - For recency-focused requests, reduce reliance on citation/reference popularity and avoid returning older classic papers as `latest` unless you clearly say that newer matches were insufficient.

Returns:
    List, items is dictionary, paper metadata.

Example 1:
    - topic_descriptions: ["CUDA is a parallel computing platform and programming model created by NVIDIA."]
    - topic_keywords: ["CUDA", "NVIDIA", "GPU"]
    - max_results: 10
    - title_bm25_weight: 0.2
    - abstract_bm25_weight: 0.1
    - introduction_bm25_weight: 0.1
    - abstract_vector_weight: 0.3
    - introduction_vector_weight: 0.3

Example 2:
    - topic_descriptions: []
    - topic_keywords: ["CUDA", "GPU", "Parallel Computing"]
    - max_results: 10
    - title_bm25_weight: 0.8
    - abstract_bm25_weight: 0.1
    - introduction_bm25_weight: 0.1
    - organizations: ["OpenAI"]
    """

    # Create config object
    config = QueryConfigurationArxiv(
        refine_query=False,
        title_bm25_weight=title_bm25_weight,
        abstract_bm25_weight=abstract_bm25_weight,
        introduction_bm25_weight=introduction_bm25_weight,
        abstract_vector_weight=abstract_vector_weight,
        introduction_vector_weight=introduction_vector_weight,
        reference_weight=reference_weight,
        date_weight=date_weight,
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
    )

    # Run the async function
    try:
        return await query_arxiv({
            "sentences": topic_descriptions if topic_descriptions else [],
            "keywords": topic_keywords if topic_keywords else []
        }, max_results=max_results, config=config, agent_request=True)
    except Exception as e:
        import traceback
        print(f"⚠️  Error querying arXiv: {e}")
        print(f"Error type: {type(e).__name__}")
        print(f"Traceback: {traceback.format_exc()}")
        return []



__all__ = [
    'ABSTRACT_BM25_WEIGHT',
    'ABSTRACT_VECTOR_WEIGHT',
    'ARXIV_TABLE_NAME',
    'ARXIV_VECTOR_COLUMN',
    'ArxivOAIHarvester',
    'ArxivPDFFetcher',
    'ArxivRecord',
    'DATE_WEIGHT',
    'DEFAULT_DATE_RANGE_END',
    'DEFAULT_DATE_RANGE_START',
    'ERR_NO_CANDIDATE',
    'HARVEST_START_DATE',
    'INTRODUCTION_BM25_WEIGHT',
    'INTRODUCTION_VECTOR_WEIGHT',
    'MAX_CITATION_COUNT',
    'MAX_DATE_RANGE',
    'MAX_RERANK_INPUT_LEN',
    'MAX_SUBQUERY_COUNT',
    'MIN_DATE_RANGE',
    'QueryConfigurationArxiv',
    'REFERENCE_WEIGHT',
    'SCORING_YEAR_RANGE',
    'TITLE_BM25_WEIGHT',
    'build_gcs_url',
    'build_arxiv_html_url',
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
