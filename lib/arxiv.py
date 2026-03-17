from __future__ import annotations

import json
import logging
import os
import random
import re
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

from lib.config import GlobalConfig
from lib.coordination import heartbeat
from lib.dataset import init
from lib.gcs import download_file as download_gcs_file
from lib.medpub import fetch_pdf, fetch_tar, fetch_txt
from lib.oai import BaseOAIHarvester
from lib.s3 import get_address_by_key, upload_file
from lib.utilitas import download, get_file_type, json_dumps, sha256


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

    def run_cycle(self, *, sleep: bool = True) -> Optional[Dict[str, int]]:
        self._prepare()
        items = self._get_unprocessed()
        probe_item = self._ensure_probe(items)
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
            time.sleep(self.sleep_seconds)
        return payload

    def run_until_idle(self) -> None:
        while True:
            stats = self.run_cycle()
            if stats is None:
                break

    # --- internals ------------------------------------------------------

    def _prepare(self) -> None:
        if self._prepared:
            return
        self._ds = init(self.dataset_name)
        self._prepared = True

    def _get_unprocessed(self) -> List[dict]:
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
        rows = self._ds.query(query, tuple(params + [self.batch_size]))
        cleaned: List[dict] = []
        for row in rows:
            data = row.copy()
            for field in list(data.keys()):
                if field.startswith('vector'):
                    data.pop(field, None)
            cleaned.append(data)
        return cleaned

    def _ensure_probe(self, items: List[dict]) -> Optional[dict]:
        if not GlobalConfig.DRYRUN:
            return None
        probe = random.choice(items) if items else self._sample_probe_item()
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

    def _sample_probe_item(self) -> Optional[dict]:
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
            rows = self._ds.query(sql)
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

    def _process_items(self, items: List[dict], probe_item: Optional[dict]) -> FetchStats:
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
                    self._process_single(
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
                        self._mark_origin_empty(meta)
                        continue
                    errors += 1
                    self._mark_origin_empty(meta)
                    raise

        return FetchStats(processed, downloaded, skipped, errors)

    def _process_single(self, meta: dict, tmpdir: str, *, dryrun_probe: bool = False) -> None:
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
                download_gcs_file(gcs_url, filename)
                self._assert_pdf(filename)
                if not GlobalConfig.DRYRUN:
                    print(f'✅ Success: {gcs_url} => {filename}')
                origin_storage_id = upload_file(filename, s3_key)
                if not GlobalConfig.DRYRUN:
                    print(f'✅ Uploaded to S3: {origin_storage_id}')
                meta['origin_storage_id'] = origin_storage_id
                self._update_origin(meta)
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
                download(candidate, filename)
                self._assert_pdf(filename)
                if not GlobalConfig.DRYRUN:
                    print(f'✅ Success: {candidate} => {filename}')
                origin_storage_id = upload_file(filename, s3_key)
                if not GlobalConfig.DRYRUN:
                    print(f'✅ Uploaded to S3: {origin_storage_id}')
                meta['origin_storage_id'] = origin_storage_id
                self._update_origin(meta)
                return
            except Exception as exc:
                if not GlobalConfig.DRYRUN:
                    print(f'⚠️ Failed {candidate}: {exc}')

        raise RuntimeError(ERR_NO_CANDIDATE)

    def _update_origin(self, meta: dict) -> None:
        if GlobalConfig.DRYRUN:
            self._record_operation('update_origin', meta)
            return
        self._ds.update_by_id(meta['id'], {
            'origin_storage_id': meta['origin_storage_id'],
        })
        if not GlobalConfig.DRYRUN:
            print(f'🔥 Inserted meta: {self._ds.snapshot(meta)}')

    def _mark_origin_empty(self, meta: dict) -> None:
        if GlobalConfig.DRYRUN:
            self._record_operation('mark_origin_empty', meta)
            return
        self._ds.update_by_id(meta['id'], {'origin_storage_id': ''})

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
                download(candidate, filename)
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

    def _init_dataset(self) -> None:
        if self.dataset_name == 'arxiv':
            return
        try:
            self.ds = init(self.dataset_name)
        except Exception as exc:
            print(
                f"❌ Unable to init src-dataset: {self.dataset_name}. Error: {exc}")
            sys.exit(1)

    def get_unprocessed(self) -> List[dict]:
        worker_count, worker_order, _ = heartbeat(
            f'{WORKER}-{self.dataset_name}')
        where_conditions = ['origin_storage_id is NULL']
        params: List[int] = []
        if worker_count > 1:
            where_conditions.append('id %% %s = %s')
            params.extend([worker_count, worker_order])
        resp = self.ds.query(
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

    def trigger(self, force: bool = False) -> None:
        if force or len(self.buffer) >= self.batch_size:
            if GlobalConfig.DRYRUN:
                print(f"Dryrun: {self.buffer}")
            else:
                self.download_data({'meta_items': self.buffer})
            self.buffer = []

    @staticmethod
    def sleep(seconds: int = 1) -> None:
        print(f'⏰ Sleeping for {seconds} second(s) to avoid rate limit...')
        time.sleep(seconds)

    def download_data(self, args) -> dict:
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
                self.sleep(1)
                download(meta['url'], filename)
                print(f"✅ Downloaded {meta['url']} to: {filename}")
                meta['origin_storage_id'] = upload_file(filename, s3_key)
                print(f"✅ Uploaded to S3: {meta['origin_storage_id']}")
            except Exception as exc:
                print(f'❌ Error handling {snapshot}: {exc}')
                print(meta)
                sys.exit(1)
            self.ds.update_by_id(meta['id'], {
                'origin_storage_id': meta['origin_storage_id'],
            })
            print(f'🔥 Inserted meta: {snapshot}')
            results.append(meta)
        print('👌 Done!')
        return {'meta_items': results}

    def run(self, file_path: Optional[str] = None, source: Optional[str] = None) -> None:
        if self.dataset_name == 'arxiv':
            fetcher = ArxivPDFFetcher(batch_size=self.batch_size)
            fetcher.run_until_idle()
            print('All Done!')
            return

        self._init_dataset()

        if self.dataset_name == 'medpub':
            assert file_path is not None, "Raw data path is required"
            match source:
                case 'txt_comm':
                    return fetch_txt(self.ds, file_path, 'comm')
                case 'txt_noncomm':
                    return fetch_txt(self.ds, file_path, 'noncomm')
                case 'txt_timebound':
                    return fetch_txt(self.ds, file_path, 'timebound')
                case 'txt_manuscript':
                    return fetch_txt(self.ds, file_path, 'manuscript')
                case 'pdf':
                    return fetch_pdf(self.ds, file_path)
                case 'tar':
                    return fetch_tar(self.ds, file_path)
                case _:
                    raise ValueError(f'Unsupported source: {source}')

        meta_items = self.get_unprocessed()
        record_index = 0
        while len(meta_items) > 0:
            for meta in meta_items:
                record_index += 1
                meta_snapshot = self.ds.snapshot(meta)
                print(
                    f"Processing row {record_index} - {meta['id']}: {meta_snapshot}")
                self.buffer.append(meta)
                self.trigger()
            meta_items = self.get_unprocessed()
        self.trigger(force=True)
        print('All Done!')


def run_fetch_workflow(dataset_name: str, file_path: Optional[str] = None, source: Optional[str] = None, batch_size: int = BATCH_SIZE):
    workflow = DatasetFetchWorkflow(dataset_name, batch_size=batch_size)
    return workflow.run(file_path=file_path, source=source)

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

ACADEMIC_ORG_KEYWORDS = (
    'academy',
    'center',
    'centre',
    'clinic',
    'cluster',
    'college',
    'department',
    'faculty',
    'hospital',
    'institute',
    'institut',
    'laboratory',
    'laboratoire',
    'observatory',
    'polytechnic',
    'research',
    'school',
    'universite',
    'universitat',
    'university',
)

CORPORATE_ORG_TOKENS = {
    'ag',
    'co',
    'company',
    'corp',
    'corporation',
    'gmbh',
    'holdings',
    'inc',
    'llc',
    'ltd',
    'plc',
}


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



def normalize_categories_flat(categories: Sequence[str]) -> Optional[List[str]]:
    flat_categories: set[str] = set()
    for raw_category in categories or []:
        if not raw_category:
            continue
        for category in str(raw_category).split():
            normalized = category.strip()
            if normalized:
                flat_categories.add(normalized)
    if not flat_categories:
        return None
    return sorted(flat_categories)


def _normalize_org_name(value: str) -> str:
    nfkd_form = unicodedata.normalize('NFD', value or '')
    without_marks = ''.join(
        char for char in nfkd_form
        if unicodedata.category(char) != 'Mn'
    )
    return ' '.join(without_marks.lower().split()).strip()


def is_research_organization_name(value: str) -> bool:
    normalized = _normalize_org_name(value)
    if not normalized:
        return False
    tokens = {
        token for token in re.split(r'[^a-z0-9]+', normalized)
        if token
    }
    if tokens & CORPORATE_ORG_TOKENS:
        return False
    return any(keyword in normalized for keyword in ACADEMIC_ORG_KEYWORDS)


def format_organizations(names: Sequence[str]) -> Optional[str]:
    organizations: List[str] = []
    seen: set[str] = set()
    for name in names or []:
        normalized = _normalize_org_name(name)
        if not normalized or normalized in seen:
            continue
        if not is_research_organization_name(name):
            continue
        seen.add(normalized)
        organizations.append(normalized)
    if not organizations:
        return None
    return ' '.join(organizations)


def fetch_arxiv_organization_names(
    ds,
    orgs_ror: Sequence[str],
    orgs_nk: Sequence[str],
) -> List[str]:
    clauses: List[str] = []
    values: List[Sequence[str]] = []
    if orgs_ror:
        clauses.append('rorid = ANY(%s)')
        values.append(list(orgs_ror))
    if orgs_nk:
        clauses.append('nkid = ANY(%s)')
        values.append(list(orgs_nk))
    if not clauses:
        return []
    sql = (
        'SELECT name FROM ts_arxiv_orgs '
        f"WHERE {' OR '.join(clauses)}"
    )
    rows = ds.query(sql, tuple(values))
    return [row['name'] for row in rows if row.get('name')]


def fetch_existing_ids(ds, paper_ids: Sequence[str]) -> set:
    if not paper_ids:
        return set()
    placeholders = ', '.join(['%s'] * len(paper_ids))
    rows = ds.query(
        f'SELECT paper_id FROM {ds.get_table_name()} WHERE paper_id IN ({placeholders})',
        tuple(paper_ids),
    )
    return {row['paper_id'] for row in rows}


def build_record_payload(record: ArxivRecord) -> dict:
    categories_flat = normalize_categories_flat(record.categories)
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
        'categories_flat': categories_flat,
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



class ArxivDerivedFieldsBackfillWorker:
    dataset_name = 'arxiv'
    sleep_seconds = 1

    def __init__(
        self,
        *,
        batch_size: int = 100,
        include_organizations: bool = False,
    ) -> None:
        self.batch_size = batch_size
        self.include_organizations = include_organizations
        self._ds = None
        self._prepared = False

    def _prepare(self) -> None:
        if self._prepared:
            return
        self._ds = init(self.dataset_name)
        self._prepared = True

    def _get_missing_categories(self) -> List[dict]:
        return self._ds.query(
            f'''
            SELECT id, categories
            FROM {self._ds.get_table_name()}
            WHERE categories_flat IS NULL
              AND categories IS NOT NULL
            ORDER BY id DESC
            LIMIT %s
            ''',
            (self.batch_size,),
        )

    def _get_missing_organizations(self) -> List[dict]:
        return self._ds.query(
            f'''
            SELECT id, orgs_ror, orgs_nk
            FROM {self._ds.get_table_name()}
            WHERE organizations IS NULL
              AND (
                COALESCE(jsonb_array_length(orgs_ror), 0) > 0
                OR COALESCE(jsonb_array_length(orgs_nk), 0) > 0
              )
            ORDER BY id DESC
            LIMIT %s
            ''',
            (self.batch_size,),
        )

    def _backfill_categories(self) -> Tuple[int, int]:
        rows = self._get_missing_categories()
        updated = 0
        for row in rows:
            categories_flat = normalize_categories_flat(row['categories'] or [])
            if not categories_flat:
                continue
            self._ds.update_by_id(
                row['id'],
                {'categories_flat': categories_flat},
            )
            updated += 1
        return len(rows), updated

    def _backfill_organizations(self) -> Tuple[int, int]:
        rows = self._get_missing_organizations()
        updated = 0
        for row in rows:
            names = fetch_arxiv_organization_names(
                self._ds,
                row.get('orgs_ror') or [],
                row.get('orgs_nk') or [],
            )
            organizations = format_organizations(names)
            if not organizations:
                continue
            self._ds.update_by_id(
                row['id'],
                {'organizations': organizations},
            )
            updated += 1
        return len(rows), updated

    def run_cycle(self, *, sleep: bool = True) -> Dict[str, object]:
        self._prepare()
        cat_processed, cat_updated = self._backfill_categories()
        org_processed = 0
        org_updated = 0
        if self.include_organizations:
            org_processed, org_updated = self._backfill_organizations()
        stats = {
            'processed': cat_processed + org_processed,
            'updated': cat_updated + org_updated,
            'categories_processed': cat_processed,
            'categories_updated': cat_updated,
            'organizations_processed': org_processed,
            'organizations_updated': org_updated,
        }
        if sleep:
            time.sleep(self.sleep_seconds)
        return {
            'dataset': self.dataset_name,
            'stats': stats,
            'operations': [],
            'active': bool(stats['processed'] or stats['updated']),
        }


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

    def persist_records(
        self,
        ds,
        records: List[ArxivRecord],
        operations: Optional[List[dict]] = None,
    ) -> Tuple[int, int]:
        if not records:
            return 0, 0
        paper_ids = [record.paper_id for record in records]
        existing = fetch_existing_ids(ds, paper_ids)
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
                ds.insert(payload, deplicate_ignore=['paper_id'])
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


__all__ = [
    'ArxivDerivedFieldsBackfillWorker',
    'ArxivOAIHarvester',
    'ArxivPDFFetcher',
    'ArxivRecord',
    'DatasetFetchWorkflow',
    'ERR_NO_CANDIDATE',
    'HARVEST_START_DATE',
    'fetch_arxiv_organization_names',
    'format_organizations',
    'normalize_categories_flat',
    'run_fetch_workflow',
]
