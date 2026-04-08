from __future__ import annotations

import json
import logging
import asyncio
import os
import random
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, List, Optional, Sequence, Tuple, Union
from xml.etree import ElementTree as ET

from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, ConfigDict

from lib.bm25_backend import (
    BM25_QUERY_FOLD_DIACRITICS,
    BM25_QUERY_LOWERCASE,
    BM25_QUERY_STEM_ENGLISH,
    bm25_candidate_k,
    build_keyword_query,
)
from lib.db import SUB_QUERY_COUNT, execute_query
from lib.env import GlobalConfig
from lib.dataset import init
from lib.llm import check_markdown_cache, ocr_and_pack
from lib.medpub import fetch_pdf, fetch_tar, fetch_txt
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
    download,
    get_public_base_url,
    pack_resp_for_agent,
    parse_identifier,
    perform_bm25_search as _perform_bm25_search,
    perform_embedding_search as _perform_embedding_search,
    query_cache_async,
    refine_query,
    rerank,
    text_encode,
    unaccent,
    upsert_cache_async,
    url_exists,
)
from lib.s3 import get_address_by_key, upload_file
from lib.utilitas import (
    download as download_file,
    get_file_type,
    json_dumps,
    sha256,
)


logger = logging.getLogger(__name__)

WORKER = 'fetch'
BATCH_SIZE = 100
ERR_NO_CANDIDATE = 'No valid PDF candidate.'
# GCS_BUCKET = ''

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
        self._ds = None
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
        self._ds = await init(self.dataset_name)
        self._prepared = True

    async def _get_unprocessed(self) -> List[dict]:
        # worker_count, worker_order, _ = heartbeat(self._heartbeat_key)
        worker_count, worker_order, _ = 1, 0, None
        where_clauses = ['origin_storage_id is NULL']
        params: List[int] = []
        if worker_count > 1:
            where_clauses.append('id %% %s = %s')
            params.extend([worker_count, worker_order])
        query = (
            f'SELECT * FROM {self._ds.get_table_name()}'
            f" WHERE {' AND '.join(where_clauses)}"
            ' ORDER BY id ASC LIMIT %s'
        )
        rows = await self._ds.query(query, tuple(params + [self.batch_size]))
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
                {'type': 'arxiv_pdf', 'paper_id': probe.get('paper_id')},
            )
            print(
                "[Dryrun] 🔍 Probing ArXiv download for paper {paper_id} (DB id {id})."
                .format(
                    paper_id=probe.get('paper_id'),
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
        if not self._ds:
            return None
        table = self._ds.get_table_name()
        queries = [
            f"SELECT * FROM {table} TABLESAMPLE SYSTEM (0.1) "
            "WHERE origin_storage_id != '' LIMIT 1",
            f"SELECT * FROM {table} TABLESAMPLE SYSTEM (1) LIMIT 1",
            f"SELECT * FROM {table} ORDER BY id DESC LIMIT 1",
        ]
        rows: List[dict] = []
        for sql in queries:
            rows = await self._ds.query(sql)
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
                "[Dryrun] ℹ️ Selected ArXiv probe candidate {paper_id} (id {id})."
                .format(paper_id=data.get('paper_id'), id=data.get('id'))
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
                snapshot = self._ds.snapshot(meta)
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
            s3_key = self._ds.get_s3_key(meta)
            self._record_operation(
                'update_origin_preview', meta, {'s3_key': s3_key})
            print(
                "[Dryrun] 🧪 Simulating ArXiv fetch workflow for paper {paper_id}."
                .format(paper_id=meta.get('paper_id'))
            )
            if not dryrun_probe:
                return

            self._dryrun_download_pdf(meta, tmpdir, s3_key)
            return

        s3_key = self._ds.get_s3_key(meta)
        filename = os.path.join(tmpdir, f"{sha256(meta['url'])}.pdf")
        meta['origin_storage_id'] = ''

        versions = self._normalized_versions(meta.get('versions') or [])
        os.environ['GCS_BUCKET'] = 'arxiv-dataset'

        for version in versions:
            gcs_url = self._build_gcs_url(meta['paper_id'], version)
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
            f"https://arxiv.org/pdf/{meta['paper_id']}.pdf",
            f"https://arxiv.org/pdf/{meta['paper_id']}",
        ]
        for candidate in candidates:
            if not candidate:
                continue
            try:
                await asyncio.to_thread(download, candidate, filename)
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
        await self._ds.update_by_id(meta['id'], {
            'origin_storage_id': meta['origin_storage_id'],
        })
        if not GlobalConfig.DRYRUN:
            print(f'🔥 Inserted meta: {self._ds.snapshot(meta)}')

    async def _mark_origin_empty(self, meta: dict) -> None:
        if GlobalConfig.DRYRUN:
            self._record_operation('mark_origin_empty', meta)
            return
        await self._ds.update_by_id(meta['id'], {'origin_storage_id': ''})

    def _normalized_versions(self, versions: List[str]) -> List[str]:
        normalized: List[str] = []
        for version in versions:
            if not version:
                continue
            version = version.strip()
            if version.startswith('v'):
                version = version[1:]
            if not version.isdigit():
                continue
            normalized.append(f'v{version}')
        if not normalized:
            normalized.append('v1')
        return normalized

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
            if 'paper_id' in meta:
                data['paper_id'] = meta['paper_id']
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
        filename = os.path.join(
            tmpdir,
            f"dryrun-{sha256(meta.get('url') or meta.get('paper_id', 'arxiv'))}.pdf",
        )
        versions = self._normalized_versions(meta.get('versions') or [])
        os.environ['GCS_BUCKET'] = 'arxiv-dataset'
        print(
            "[Dryrun] ⬇️ Attempting ArXiv PDF download from preferred sources for {paper_id}."
            .format(paper_id=meta.get('paper_id'))
        )

        def _cleanup() -> None:
            try:
                os.remove(filename)
            except OSError:
                pass

        for version in versions:
            gcs_url = self._build_gcs_url(meta['paper_id'], version)
            try:
                from lib.gcs import download_file as download_gcs_file

                download_gcs_file(gcs_url, filename)
                self._assert_pdf(filename)
                print(f"[Dryrun] ✅ Downloaded via GCS: {gcs_url}")
                self._record_operation(
                    'simulate_update_origin',
                    meta,
                    {
                        'table': self._ds.get_table_name(),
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
            f"https://arxiv.org/pdf/{meta['paper_id']}.pdf",
            f"https://arxiv.org/pdf/{meta['paper_id']}",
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
                        'table': self._ds.get_table_name(),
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
        table = self._ds.get_table_name()
        return (
            f"UPDATE {table} SET origin_storage_id = '{self._planned_origin_storage_id(s3_key)}' "
            f"WHERE id = {meta.get('id')};"
        )
# ---------------------------------------------------------------------------
# General fetch workflow (delegates to dataset-specific handlers)


class DatasetFetchWorkflow:
    def __init__(self, dataset_name: str, batch_size: int = BATCH_SIZE):
        self.dataset_name = dataset_name
        self.batch_size = batch_size
        self.ds = None
        self.buffer: List[dict] = []

    async def _init_dataset(self) -> None:
        if self.dataset_name == 'arxiv':
            return
        try:
            self.ds = await init(self.dataset_name)
        except Exception as exc:
            print(
                f"❌ Unable to init src-dataset: {self.dataset_name}. Error: {exc}")
            sys.exit(1)

    async def get_unprocessed(self) -> List[dict]:
        worker_count, worker_order = 1, 0
        where_conditions = ['origin_storage_id is NULL']
        params: List[int] = []
        if worker_count > 1:
            where_conditions.append('id %% %s = %s')
            params.extend([worker_count, worker_order])
        resp = await self.ds.query(
            f"SELECT * FROM {self.ds.get_table_name()} WHERE {' AND '.join(where_conditions)} "
            'ORDER BY id ASC LIMIT %s',
            tuple(params + [self.batch_size]),
        )
        results: List[dict] = []
        for item in resp:
            new_item = item.copy()
            for field in item.keys():
                if field.startswith('vector'):
                    new_item.pop(field, None)
            results.append(new_item)
        return results

    async def trigger(self, force: bool = False) -> None:
        if force or len(self.buffer) >= self.batch_size:
            if GlobalConfig.DRYRUN:
                print(f"Dryrun: {self.buffer}")
            else:
                await self.download_data({'meta_items': self.buffer})
            self.buffer = []

    @staticmethod
    async def sleep(seconds: int = 1) -> None:
        print(f'⏰ Sleeping for {seconds} second(s) to avoid rate limit...')
        await asyncio.sleep(seconds)

    async def download_data(self, args) -> dict:
        meta_items = args['meta_items'] if isinstance(
            args['meta_items'], list) else [args['meta_items']]
        task_hash = sha256(json_dumps(meta_items))
        temp_path = tempfile.TemporaryDirectory(suffix=f'-{task_hash}')
        results = []
        for meta in meta_items:
            snapshot = self.ds.snapshot(meta)
            print(f'✨ Processing item: {snapshot}')
            s3_key = self.ds.get_s3_key(meta)
            match self.dataset_name:
                case 'arxiv':
                    raise RuntimeError(
                        'ArXiv PDF fetching is handled by ArxivPDFFetcher.')
                case _:
                    suffix = 'jpg'
            filename = os.path.join(
                temp_path.name, f"{sha256(meta['url'])}.{suffix}")
            try:
                await self.sleep(1)
                await asyncio.to_thread(download, meta['url'], filename)
                print(f"✅ Downloaded {meta['url']} to: {filename}")
                meta['origin_storage_id'] = await asyncio.to_thread(
                    upload_file, filename, s3_key
                )
                print(f"✅ Uploaded to S3: {meta['origin_storage_id']}")
            except Exception as exc:
                print(f'❌ Error handling {snapshot}: {exc}')
                print(meta)
                sys.exit(1)
            await self.ds.update_by_id(meta['id'], {
                'origin_storage_id': meta['origin_storage_id'],
            })
            print(f'🔥 Inserted meta: {snapshot}')
            results.append(meta)
        print('👌 Done!')
        return {'meta_items': results}

    async def run(self, file_path: Optional[str] = None, source: Optional[str] = None) -> None:
        if self.dataset_name == 'arxiv':
            fetcher = ArxivPDFFetcher(batch_size=self.batch_size)
            await fetcher.run_until_idle()
            print('All Done!')
            return

        await self._init_dataset()

        if self.dataset_name == 'medpub':
            assert file_path is not None, "Raw data path is required"
            match source:
                case 'txt_comm':
                    return await fetch_txt(self.ds, file_path, 'comm')
                case 'txt_noncomm':
                    return await fetch_txt(self.ds, file_path, 'noncomm')
                case 'txt_timebound':
                    return await fetch_txt(self.ds, file_path, 'timebound')
                case 'txt_manuscript':
                    return await fetch_txt(self.ds, file_path, 'manuscript')
                case 'pdf':
                    return await fetch_pdf(self.ds, file_path)
                case 'tar':
                    return await fetch_tar(self.ds, file_path)
                case _:
                    raise ValueError(f'Unsupported source: {source}')

        meta_items = await self.get_unprocessed()
        record_index = 0
        while len(meta_items) > 0:
            for meta in meta_items:
                record_index += 1
                meta_snapshot = self.ds.snapshot(meta)
                print(
                    f"Processing row {record_index} - {meta['id']}: {meta_snapshot}")
                self.buffer.append(meta)
                await self.trigger()
            meta_items = await self.get_unprocessed()
        await self.trigger(force=True)
        print('All Done!')


def run_fetch_workflow(dataset_name: str, file_path: Optional[str] = None, source: Optional[str] = None, batch_size: int = BATCH_SIZE):
    workflow = DatasetFetchWorkflow(dataset_name, batch_size=batch_size)
    return asyncio.run(workflow.run(file_path=file_path, source=source))

# ---------------------------------------------------------------------------
# ArXiv OAI harvesting


ARXIV_DATASET = 'arxiv'
PROGRESS_TABLE = 'ts_arxiv_oai_progress'
OAI_ENDPOINT = 'https://oaipmh.arxiv.org/oai'
HARVEST_START_DATE = date(2025, 1, 1)
REQUEST_TIMEOUT = (10, 60)
SLEEP_SECONDS = 10

OAI_NS = {'oai': 'http://www.openarchives.org/OAI/2.0/'}
ARXIV_NS = {'arxiv': 'http://arxiv.org/OAI/arXiv/'}


@dataclass
class ArxivRecord:
    paper_id: str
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
    versions: List[str]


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


def extract_versions(arxiv_node: ET.Element) -> List[str]:
    versions: List[str] = []
    for version_node in arxiv_node.findall('arxiv:version', ARXIV_NS):
        name = version_node.get('version') or version_node.get('name')
        if name:
            versions.append(name.strip())
    if not versions:
        versions.append('v1')
    return versions


def infer_pub_date_year_month(paper_id: str) -> Optional[int]:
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
        'title': record.title,
        'abstract': record.abstract,
        'authors': record.authors,
        'comments': record.comments,
        'journal_ref': record.journal_ref,
        'doi': record.doi,
        'report_no': record.report_no,
        'categories': record.categories,
        'license': record.license,
        'versions': record.versions,
        'created': _iso_or_none(record.created),
        'updated': _iso_or_none(record.updated),
    }


def build_fingerprint(record: ArxivRecord) -> str:
    return sha256(
        json.dumps(
            record_to_dict(record),
            sort_keys=True,
            ensure_ascii=False,
        ),
    )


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


async def fetch_existing_ids(ds, paper_ids: Sequence[str]) -> set:
    if not paper_ids:
        return set()
    placeholders = ', '.join(['%s'] * len(paper_ids))
    rows = await ds.query(
        f'SELECT paper_id FROM {ds.get_table_name()} WHERE paper_id IN ({placeholders})',
        tuple(paper_ids),
    )
    return {row['paper_id'] for row in rows}


def build_record_payload(record: ArxivRecord) -> dict:
    payload = {
        'paper_id': record.paper_id,
        'submitter': [],
        'authors': record.authors,
        'title': record.title,
        'comments': record.comments,
        'journal_ref': record.journal_ref,
        'doi': record.doi,
        'report_no': record.report_no,
        'categories': record.categories,
        'versions': record.versions,
        'hash': build_fingerprint(record),
        'url': f'https://arxiv.org/pdf/{record.paper_id}',
        'license': record.license,
        'abstract': record.abstract,
    }
    if record.created:
        payload['created_at'] = record.created.isoformat()
    if record.updated:
        payload['updated_at'] = record.updated.isoformat()
    pub_ym = infer_pub_date_year_month(record.paper_id)
    if pub_ym is not None:
        payload['pub_date_year_month'] = pub_ym
    return payload


class ArxivOAIHarvester(BaseOAIHarvester[ArxivRecord]):
    def __init__(self) -> None:
        super().__init__(
            dataset_name=ARXIV_DATASET,
            progress_table=PROGRESS_TABLE,
            oai_endpoint=OAI_ENDPOINT,
            harvest_start_date=HARVEST_START_DATE,
            metadata_prefix='arXiv',
            request_timeout=REQUEST_TIMEOUT,
            sleep_seconds=SLEEP_SECONDS,
            logger=logger,
            debug_prefix='ArXivOAI',
        )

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
            versions = extract_versions(arxiv_node)
            records.append(ArxivRecord(
                paper_id=paper_id,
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
                versions=versions,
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

    async def persist_records(
        self,
        ds,
        records: List[ArxivRecord],
        operations: Optional[List[dict]] = None,
    ) -> Tuple[int, int]:
        if not records:
            return 0, 0
        paper_ids = [record.paper_id for record in records]
        existing = await fetch_existing_ids(ds, paper_ids)
        inserted = 0
        skipped = 0
        for record in records:
            payload = build_record_payload(record)
            if GlobalConfig.DRYRUN:
                print('[Dryrun] Prepared payload',
                      json.dumps(payload, ensure_ascii=False))
            if record.paper_id in existing:
                skipped += 1
                if operations is not None:
                    operations.append({
                        'action': 'skip_existing',
                        'paper_id': record.paper_id,
                    })
                continue
            if operations is not None and GlobalConfig.DRYRUN:
                operations.append({
                    'action': 'insert_ts_arxiv',
                    'payload': payload,
                })
            else:
                await ds.insert(payload, deplicate_ignore=['paper_id'])
            inserted += 1
            existing.add(record.paper_id)
        return inserted, skipped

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

ARXIV_TABLE_NAME = "ts_arxiv"
ARXIV_SECTION_TABLE_NAME = "ts_arxiv_sections"
ARXIV_VECTOR_COLUMN = "vector"
ARXIV_TITLE_BM25_INDEX_NAME = 'public.ts_arxiv_title_index_bm25'
ARXIV_ABSTRACT_BM25_INDEX_NAME = 'public.ts_arxiv_abstract_index_bm25'
ARXIV_INTRODUCTION_BM25_INDEX_NAME = (
    'public.ts_arxiv_sections_introduction_text_index_bm25'
)

# data features
GCS_ARXIV_BUCKET = 'arxiv-dataset'
MAX_CITATION_COUNT = 50
DEFAULT_DATE_RANGE_START = 0
DEFAULT_DATE_RANGE_END = 999999
MIN_DATE_RANGE = 0
MAX_DATE_RANGE = 999999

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
    str_sql, values = [], []  # ? sql: "ts_arxiv.stage > 0"
    categories = assert_categories(categories)
    organizations = assert_organizations(organizations)
    if date_range_start != MIN_DATE_RANGE or date_range_end != MAX_DATE_RANGE:
        str_sql.append(f"""ts_arxiv.pub_date_year_month BETWEEN %s AND %s""")
        values.extend([date_range_start, date_range_end])
    if categories:
        str_sql.append(
            f"""ts_arxiv.categories_flat && ARRAY['{"','".join(categories)}']::text[]""")
    if organizations:
        str_sql.append(f"""({" OR ".join([
            f"ts_arxiv.organizations ILIKE %s" for _ in organizations
        ])})""")
        values.extend([f'%{o}%' for o in organizations if o])
    return ' AND '.join(str_sql), values


def template_vector_search_ts_arxiv(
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


def template_bm25_search_ts_arxiv_title_abstract(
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


def template_bm25_search_ts_arxiv_introduction(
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
        JOIN ts_arxiv USING (id)
        {filter_sql}
        ORDER BY introduction_bm25_score DESC, {table_name}.id
        OFFSET %s LIMIT %s"""
    values = (query_text, candidate_k, *filter_values, 0, SUB_QUERY_COUNT)
    return sql, values


def template_get_sorting_meta(ids: list) -> tuple:
    ids = [assert_id(id) for id in ids]
    sql = f"""SELECT id, citation_count, pub_date_year_month
        FROM ts_arxiv WHERE id IN ('{"','".join(ids)}')"""
    return sql, ()


def template_fetch_arxiv_paper_info(ids: list, id_type) -> tuple:
    sql = f"""SELECT ts_arxiv.id, ts_arxiv.paper_id, ts_arxiv.submitter,
        ts_arxiv.authors, ts_arxiv.title, ts_arxiv.comments,
        ts_arxiv.journal_ref, ts_arxiv.doi, ts_arxiv.report_no,
        ts_arxiv.versions, ts_arxiv.url, ts_arxiv.license,
        ts_arxiv.abstract, ts_arxiv.categories, ts_arxiv.citation_count,
        COALESCE(ts_arxiv.pub_date_year_month, 0) AS pub_date_year_month,
        COALESCE(ts_arxiv.introduction, ts_arxiv_sections.introduction_text, '')
            as introduction,
        ts_arxiv.orgs_ror, ts_arxiv.orgs_nk,
        ts_arxiv.hash
        FROM ts_arxiv LEFT JOIN ts_arxiv_sections
        ON ts_arxiv.id = ts_arxiv_sections.id
        WHERE ts_arxiv.{id_type} IN ('{"','".join([assert_id(id) for id in ids])}')
        """
    return sql, ()


async def get_arxiv_knowledge_cutoff_date() -> Optional[str]:
    """Return the latest publication month available in ts_arxiv as a YYYY-MM string."""
    sql = "SELECT MAX(pub_date_year_month) AS cutoff FROM ts_arxiv"
    result = await execute_query(sql, ())
    cutoff_value = result[0]['cutoff'] if result else None
    if not cutoff_value:
        return None
    try:
        cutoff_int = int(cutoff_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid pub_date_year_month value: {cutoff_value}") from exc
    year, month = divmod(cutoff_int, 100)
    if not 1 <= month <= 12:
        raise ValueError(
            f"Invalid month extracted from pub_date_year_month: {cutoff_int}")
    return f"{year:04d}-{month:02d}"


def assert_categories(categories: Optional[list[str]] = None) -> list[str]:
    res = {}
    for c in categories or []:
        if not isinstance(c, str):
            raise ValueError(
                f"Category must be a list[str] (https://arxiv.org/category_taxonomy): {c}")
        if re.match(r'^[a-zA-Z0-9]+\.[a-zA-Z0-9]+$', c):
            res[c] = True
    return list(res.keys())


def assert_organizations(organizations: Optional[list[str]] = None) -> list[str]:
    res = {}
    for o in organizations or []:
        if not isinstance(o, str):
            raise ValueError(f"Organization must be a list[str]: {o}")
        res[unaccent(o).lower()] = True
    return list(res.keys())


def assert_id(id: Union[str, int]) -> str:
    id = str(id)
    if re.match(r'^[a-zA-Z0-9\.\-\_\:]*$', id) is None:
        raise ValueError(f"Invalid document id: {id}")
    return id


def get_pub_date_score(pub_date_year_month):
    pub_date_year_month = pub_date_year_month or 0
    today = date.today()
    start_date = today - relativedelta(years=SCORING_YEAR_RANGE)
    min_pub_date = start_date.year * 100 + start_date.month
    max_pub_date = today.year * 100 + today.month
    return max(0, min(1,
                      (pub_date_year_month - min_pub_date) /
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


async def query_orgs(ror_ids: list[str], nk_ids: list[str]) -> list:
    sql = f"""SELECT * FROM ts_arxiv_orgs
        WHERE rorid IN ('{"','".join(ror_ids)}')
        OR nkid IN ('{"','".join(nk_ids)}')"""
    return await execute_query(sql, ())


def format_arxiv_pub_date(pub_date_year_month: Optional[int]) -> str:
    if not pub_date_year_month:
        return "0000-00-00"
    try:
        digits = f"{int(pub_date_year_month):06d}"
        year = digits[:4]
        month = digits[4:6]
        return f"{year}-{month}-00"
    except Exception:
        return "0000-00-00"


def normalized_versions(versions: List[str]) -> List[str]:
    normalized: List[str] = []
    for version in versions:
        if not version:
            continue
        if isinstance(version, dict):
            version = version.get('version') or ''
        version = version.strip()
        if version.startswith('v'):
            version = version[1:]
        if not version.isdigit():
            continue
        normalized.append(f'v{version}')
    if not normalized:
        normalized.append('v1')
    return normalized


def pack_arxiv_meta(meta: dict) -> dict:
    hash_value = meta.get('hash') or ''
    id = f'arxiv:hash:{hash_value}' if hash_value else ''
    paper_id = meta.get('paper_id') or ''
    url_source = f"https://arxiv.org/abs/{paper_id}" if paper_id else ''
    base_url = get_public_base_url()
    url_ii = f"{base_url}/documents/{id}" if id else ''
    url_markdown = f"{base_url}/api/markdown/plain/{id}" if id else ''
    return {
        'id': id,
        'doi': meta.get('doi') or '',
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': meta.get('organizations') or [],
        'categories': meta.get('categories') or [],
        'pub_date': format_arxiv_pub_date(meta.get('pub_date_year_month')),
        'journal': meta.get('journal_ref') or '',
        'license': meta.get('license') or '',
        'reference_count': meta.get('citation_count') or 0,
        'url_ii': url_ii,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'extended': {
            '_id': meta.get('id') or 0,
            'hash': hash_value,
            'paper_id': paper_id,
            'submitter': meta.get('submitter') or [],
            'report_no': meta.get('report_no') or '',
            'versions': normalized_versions(meta.get('versions') or []),
            'url_pdf': meta.get('url') or '',
            'comments': meta.get('comments') or '',
        },
    }


async def get_arxiv_source_meta_by_id(identifier: str) -> Optional[dict]:
    """
    Fetch arXiv paper metadata using the official arXiv API (http://export.arxiv.org/api/query).
    Supports unified identifiers: arxiv:paper_id:xxxx, arxiv:id:xxxx.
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
        "query": f"arxiv:paper_id:{paper_id}",
    }

    cached_result = await query_cache_async(query_cache_key)
    if cached_result:
        return cached_result

    url = f"http://export.arxiv.org/api/query?id_list={paper_id}"
    print(f"Fetching arXiv meta from API: {url}")
    xml_data = await download(url)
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

        pub_date_year_month = 0
        if published:
            try:
                dt = datetime.fromisoformat(published.replace('Z', '+00:00'))
                pub_date_year_month = dt.year * 100 + dt.month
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
            'hash': '',
            'paper_id': paper_id,
            'doi': doi,
            'title': title,
            'abstract': summary,
            'introduction': '',
            'authors': authors,
            'organizations': [],
            'categories': categories,
            'pub_date_year_month': pub_date_year_month,
            'journal_ref': journal_ref,
            'license': license_url,
            'citation_count': 0,
            'submitter': [],
            'report_no': '',
            'versions': [],
            'url': pdf_url,
            'comments': comments
        }

        packed_meta = pack_arxiv_meta(meta)

        # Override fields to match system conventions for API-sourced items
        base_url = get_public_base_url()
        unified_id = f"arxiv:paper_id:{paper_id}"

        packed_meta['id'] = unified_id
        packed_meta['url_ii'] = f"{base_url}/documents/{unified_id}"
        packed_meta['url_markdown'] = f"{base_url}/api/markdown/plain/{unified_id}"

        print(f'✈️ OTF arXiv Meta fetched: {unified_id}')
        await upsert_cache_async(query_cache_key, packed_meta)
        return packed_meta

    except Exception as e:
        print(f"Error parsing arXiv API response: {e}")
        import traceback
        traceback.print_exc()
        return None


async def get_arxiv_paper_info_by_id(
    ids: Union[list[str], list[int], tuple[str], tuple[int], str, int],
    raw: bool = False
):
    multiple = isinstance(ids, (list, tuple))
    if not multiple:
        ids = [ids]
    if len(ids) == 0:
        return []
    if isinstance(ids[0], int):
        id_type = "id"
    else:
        _, id_type, _ = parse_identifier(ids[0])
        ids = [parse_identifier(id)[2] for id in ids]
    sql, values = template_fetch_arxiv_paper_info(ids, id_type)
    res = await execute_query(sql, values)
    org_ror_ids, org_nk_ids, org_ror_map, org_nk_map = set(), set(), {}, {}
    for r in res:
        r['categories'] = [r['categories']] if isinstance(
            r['categories'], str
        ) else r['categories']
        r['categories'] = [item for s in r['categories']
                           for item in s.split(' ')]
        r['introduction'] = r['introduction'] or ''
        for o in r['orgs_ror']:
            org_ror_ids.add(o)
        for o in r['orgs_nk']:
            org_nk_ids.add(o)
    orgs = await query_orgs(list(org_ror_ids), list(org_nk_ids))
    for o in orgs:
        org_ror_map[o['rorid']] = o['name']
        org_nk_map[o['nkid']] = o['name']
    for r in res:
        mapped_orgs = []
        for o in r['orgs_ror']:
            if o in org_ror_map:
                mapped_orgs.append(org_ror_map[o])
        for o in r['orgs_nk']:
            if o in org_nk_map:
                mapped_orgs.append(org_nk_map[o])
        r['organizations'] = mapped_orgs
    if not raw:
        res = [pack_arxiv_meta(r) for r in res]
    res = res if multiple else (res[0] if res else None)
    if res == None and not multiple and id_type in ("paper_id"):
        res = await get_arxiv_source_meta_by_id(f"arxiv:{id_type}:{ids[0]}")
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


def pack_max_score(values):
    values = [value for value in values if isinstance(value, (int, float))]
    if not values:
        return "N/A"
    return f"{max(values):.4f}"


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
    # if topic is parsed and ready
    if isinstance(topic, dict) and ('sentences' in topic or 'keywords' in topic):
        tp_resp = {
            "sentences": topic['sentences'] if 'sentences' in topic else [],
            "keywords": topic['keywords'] if 'keywords' in topic else []
        }
    # if topic is a wrong format
    if not isinstance(topic, str):
        topic = json.dumps(topic).replace('"', ' ').replace(
            '{', ' ').replace('}', ' ').strip()
    # if topic is not ready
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
            template_bm25_search_ts_arxiv_title_abstract,
            ARXIV_TABLE_NAME, ext_args={
                **search_filter_args,
                "title_bm25_weight": config.title_bm25_weight,
                "abstract_bm25_weight": config.abstract_bm25_weight,
            }
        )))
    if config.introduction_bm25_weight > 0 and tp_resp['keywords']:
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp['keywords'], template_bm25_search_ts_arxiv_introduction,
            ARXIV_SECTION_TABLE_NAME, ext_args=search_filter_args
        )))
    if vector_weight > 0 and tp_resp["vector"]:
        tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
            tp_resp["vector"], template_vector_search_ts_arxiv,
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
            row['date_score'] = get_pub_date_score(row['pub_date_year_month'])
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
            url = f"{row['url'][:37]}..." if len(
                row['url']) >= 40 else row['url']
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


async def check_arxiv_paper_cache(hash: str) -> str:
    paper_tar_url = f"{os.getenv('S3_ROOT')}/{hash[0:2]}/{hash[2:4]}/{hash}.md"
    print(f"🔍 Checking: {paper_tar_url}")
    return paper_tar_url if await url_exists(paper_tar_url) else None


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
            content = await download(gcs_url)
            if content:
                print(f'arXiv MD => Downloaded from GCS mirror: {gcs_url}')
                return content
        except Exception:
            pass

    # Fallback to official arXiv URL
    arxiv_url = f"https://arxiv.org/pdf/{paper_id}.pdf"
    print(f'arXiv MD => Fallback to official arXiv: {arxiv_url}')
    return await download(arxiv_url)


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
                    file_content = await download(gcs_url)
                    if file_content:
                        return None, file_content.decode('utf-8') if isinstance(file_content, bytes) else file_content
                return gcs_url, None
        except Exception as e:
            print(f'⚠️ Error checking GCS cache: {e}')
    # Fallback: Download PDF and OCR
    paper_id = meta.get('extended', {}).get('paper_id', '')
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
    # Check arXiv paper cache (from indexing pipeline)
    hash_val = meta.get('extended', {}).get('hash', '')
    try:
        url = await check_arxiv_paper_cache(hash_val)
        if url:
            file_content = await download(url)
            if file_content:
                print('arXiv MD => Downloaded from cache:', url)
                return None, f"**PREVIEW ONLY**'\n\n'" + file_content
    except Exception as e:
        print(f'⚠️ Error checking or downloading from cache: {e}')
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
    'ARXIV_SECTION_TABLE_NAME',
    'ARXIV_TABLE_NAME',
    'ARXIV_VECTOR_COLUMN',
    'ArxivOAIHarvester',
    'ArxivPDFFetcher',
    'ArxivRecord',
    'DATE_WEIGHT',
    'DEFAULT_DATE_RANGE_END',
    'DEFAULT_DATE_RANGE_START',
    'DatasetFetchWorkflow',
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
    'download_arxiv_pdf',
    'expand_markdown_placeholders',
    'fetch_arxiv_markdown_by_paper_id_or_hash_for_view',
    'get_arxiv_knowledge_cutoff_date',
    'get_arxiv_markdown_content',
    'get_arxiv_paper_info_by_id',
    'get_arxiv_source_meta_by_id',
    'query_arxiv',
    'query_arxiv_tool',
    'run_fetch_workflow',
]
