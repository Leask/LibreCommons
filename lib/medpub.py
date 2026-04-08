from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import re
import shutil
import calendar
import tempfile
import time
from datetime import date
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

import requests

from lib.env import GlobalConfig
from lib.oai import BaseOAIHarvester
from lib.db import batch_insert, execute, query
from lib.s3 import (
    get_address_by_key as _get_address_by_key,
    get_url_by_key as _get_url_by_key,
    upload_file,
)
from lib.utilitas import HEADERS, json_dumps, run
from psycopg.types.json import Jsonb


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# MedPub S3/FTP fetch helpers


S3_ENDPOINT = os.getenv('S3_ENDPOINT') or None
S3_BUCKET = 'medpub'
SUB_DIR_PDF = 'oa_pdf'
SUB_DIR_TXT = 'oa_txt'
SUB_DIR_TAR = 'oa_package'
BATCH_SIZE = 100
FETCH_PASS = 2
LIVE_TIME = 60 * 60 * 24  # 24 hours

buffer: List[List[str]] = []


def get_address_by_key(sub_dir, rel_path):
    return _get_address_by_key(os.path.join(sub_dir, rel_path), S3_BUCKET)


def get_url_by_key(key):
    return _get_url_by_key(key, S3_BUCKET)


def get_address_by_key_pdf(rel_path):
    return get_address_by_key(SUB_DIR_PDF, rel_path)


def get_url_by_key_pdf(key):
    return get_url_by_key(key)


def get_address_by_key_txt(rel_path):
    return get_address_by_key(SUB_DIR_TXT, rel_path)


def get_url_by_key_txt(key):
    return get_url_by_key(key)


async def check_buffer_txt(force=False, source=None, file_path=None):
    global buffer
    if len(buffer) >= BATCH_SIZE or force:
        sql_ins = """
        UPDATE ts_medpub SET origin_storage_id_txt = %s
        WHERE article_ids @> %s AND origin_storage_id_txt = ''
        """
        sql_tag = f"""
        UPDATE ts_medpub
        SET tags = tags || '{{"oa": true, "{source}": true}}'::jsonb
        WHERE article_ids @> %s
        AND NOT tags @> '{{"oa": true, "{source}": true}}'::jsonb
        """
        try:
            await batch_insert(sql_ins, buffer)
            await batch_insert(sql_tag, [[x[1]] for x in buffer])
            print(f'✅ Update {len(buffer)} records')
            if file_path:
                for record in buffer:
                    try:
                        local_path = os.path.join(
                            file_path, record[0].split('/')[-1])
                        if os.path.exists(local_path):
                            os.remove(local_path)
                            print(f'🗑️ Deleted {local_path}')
                    except Exception as exc:
                        print(f'⚠️ Failed to delete {local_path}: {exc}')
        except Exception as exc:
            print(f'❌ Update failed: {exc}')
        buffer = []


async def fetch_txt(ds, file_path, source):
    global buffer
    with os.scandir(file_path) as entries:
        for entry in entries:
            if entry.name.lower().endswith('.txt'):
                match = re.search(r'PMC(\d+)\.txt$', entry.name)
                if match:
                    pmc_id = match.group(1)
                    rel_path = entry.name
                    s3_key = get_address_by_key_txt(
                        os.path.join(source, rel_path))
                    s3_url = get_url_by_key_txt(s3_key)
                    print(f'🌟 Found {pmc_id} => {s3_url}')
                    buffer.append([
                        s3_key,
                        f'[{{"Value": "PMC{pmc_id}", "IdType": "pmc"}}]',
                    ])
                    await check_buffer_txt(
                        force=False, source=source, file_path=file_path)
    await check_buffer_txt(force=True, source=source, file_path=file_path)


async def check_buffer_pdf(force=False):
    global buffer
    if len(buffer) >= BATCH_SIZE or force:
        sql_ins = """
        UPDATE ts_medpub SET origin_storage_id_pdf = %s
        WHERE article_ids @> %s AND origin_storage_id_pdf = ''
        """
        sql_tag = """
        UPDATE ts_medpub SET tags = tags || '{"oa": true}'::jsonb
        WHERE article_ids @> %s AND NOT tags @> '{"oa": true}'::jsonb
        """
        try:
            await batch_insert(sql_ins, buffer)
            await batch_insert(sql_tag, [[x[1]] for x in buffer])
            print(f'✅ Update {len(buffer)} records')
        except Exception as exc:
            print(f'❌ Update failed: {exc}')
        buffer = []


async def fetch_pdf(ds, file_path):
    global buffer
    for first_level in sorted(os.listdir(file_path)):
        first_path = os.path.join(file_path, first_level)
        if not os.path.isdir(first_path):
            continue
        for second_level in sorted(os.listdir(first_path)):
            second_path = os.path.join(first_path, second_level)
            if not os.path.isdir(second_path):
                continue
            for filename in sorted(os.listdir(second_path)):
                if filename.lower().endswith('.pdf'):
                    match = re.search(r'PMC(\d+)\.pdf$', filename)
                    if match:
                        pmc_id = match.group(1)
                        rel_path = os.path.join(
                            first_level, second_level, filename)
                        s3_key = get_address_by_key_pdf(rel_path)
                        s3_url = get_url_by_key_pdf(s3_key)
                        print(f'🌟 Found {pmc_id} => {s3_url}')
                        buffer.append([
                            s3_key,
                            f'[{{"Value": "PMC{pmc_id}", "IdType": "pmc"}}]',
                        ])
                        await check_buffer_pdf(force=False)
    await check_buffer_pdf(force=True)


def find_tar_files(directory):
    tar_files = []
    for root, _, files in os.walk(directory):
        for file in files:
            if file.lower().endswith('.tar.gz'):
                tar_files.append(os.path.join(root, file))
    return tar_files


async def check_buffer_tar(force=False):
    global buffer
    if len(buffer) >= BATCH_SIZE or force:
        sql_ins = """
        UPDATE ts_medpub SET origin_storage_id_tar = %s
        WHERE article_ids @> %s AND origin_storage_id_tar = ''
        """
        sql_tag = """
        UPDATE ts_medpub SET tags = tags || '{"oa": true}'::jsonb
        WHERE article_ids @> %s AND NOT tags @> '{"oa": true}'::jsonb
        """
        try:
            await batch_insert(sql_ins, buffer)
            await batch_insert(sql_tag, [[x[1]] for x in buffer])
            print(f'✅ Update {len(buffer)} records')
        except Exception as exc:
            print(f'❌ Update failed: {exc}')
            return False
        buffer = []
    return True


def get_unprocessed_tar(file_path):
    name = 'MEDPUB_TAR_FETCH'
    # worker_count, worker_order, _ = heartbeat(name, live_time=LIVE_TIME)
    worker_count, worker_order, _ = 1, 0, False
    for first_level in sorted(os.listdir(file_path)):
        if len(first_level) == 2 \
                and os.path.isdir(os.path.join(file_path, first_level)) \
                and int(first_level, 16) % worker_count == worker_order:
            return first_level
    return None


async def fetch_tar(ds, file_path):
    global buffer
    first_level = get_unprocessed_tar(file_path)
    while first_level is not None:
        failed = False
        for i in range(FETCH_PASS):
            try:
                ftp_mirror(file_path, first_level)
                print(f'✅ Fetched {first_level} @ {i} pass')
            except Exception as exc:
                print(f'❌ Failed to fetch {first_level} @ {i} pass: {exc}')
                failed = True
                break
            try:
                s5_sync(file_path, first_level)
                print(f'✅ Synced {first_level} @ {i} pass')
            except Exception as exc:
                print(f'❌ Failed to sync {first_level} @ {i} pass: {exc}')
                failed = True
                break
        if failed:
            print(f'❌ Failed to fetch/sync {first_level}')
            first_level = get_unprocessed_tar(file_path)
            continue
        tar_files = find_tar_files(os.path.join(file_path, first_level))
        for tar_file in tar_files:
            rel_path = os.path.relpath(tar_file, file_path)
            match = re.search(r'PMC(\d+)\.tar\.gz$', tar_file)
            if match:
                pmc_id = match.group(1)
                s3_key = get_address_by_key(SUB_DIR_TAR, rel_path)
                s3_url = get_url_by_key(s3_key)
                print(f'🌟 Found {pmc_id} => {s3_url}')
                buffer.append([
                    s3_key,
                    f'[{{"Value": "PMC{pmc_id}", "IdType": "pmc"}}]',
                ])
                if not await check_buffer_tar(force=False):
                    failed = True
        if not await check_buffer_tar(force=True):
            failed = True
        if failed:
            print(f'❌ Failed to insert {first_level}')
            first_level = get_unprocessed_tar(file_path)
            continue
        print(f'✅ Inserted {first_level}')
        try:
            local_path = os.path.join(file_path, first_level)
            shutil.rmtree(local_path)
            print(f'🗑️ Deleted {local_path}')
        except Exception as exc:
            print(f'⚠️ Failed to delete {local_path}: {exc}')
        first_level = get_unprocessed_tar(file_path)


def generate_hex_sub_task():
    hex_codes = []
    for i in range(256):
        hex_code = format(i, '02x')
        hex_codes.append(f"'{hex_code}'")
    return hex_codes


def ftp_mirror(file_path, sub_dir):
    cpus = os.cpu_count() - 2
    if cpus < 2:
        cpus = 2
    run(
        f'lftp -e "mirror --continue --only-newer --no-perms --use-cache '
        f'--parallel={cpus} --verbose /pub/pmc/oa_package/{sub_dir} '
        f'{file_path}/{sub_dir}; quit" ftp.ncbi.nlm.nih.gov',
        live=True,
    )


def s5_sync(file_path, sub_dir):
    s3_endpoint = f' --endpoint-url {S3_ENDPOINT}' if S3_ENDPOINT else ''
    path = os.path.join(file_path, sub_dir)
    run(f's5cmd{s3_endpoint} sync {path}/ s3://medpub/{SUB_DIR_TAR}/{sub_dir}/', live=True)

# ---------------------------------------------------------------------------
# MedPub tarball fetcher


TAR_BASE_URL = 'https://ftp.ncbi.nlm.nih.gov/pub/pmc/oa_package'
DEFAULT_TAR_TIMEOUT = (5, 120)
ERR_NO_PMCID = 'No PMCID available for MedPub record.'
ERR_TAR_NOT_FOUND = 'Tarball not available for MedPub record.'


@dataclass
class TarFetchStats:
    processed: int
    downloaded: int
    skipped: int
    errors: int


class PubMedTarFetcher:
    dataset_name = 'pubmed'
    sleep_seconds = 3

    def __init__(self, *, batch_size: int = 25, request_timeout: Tuple[int, int] = DEFAULT_TAR_TIMEOUT) -> None:
        self.batch_size = batch_size
        self.request_timeout = request_timeout
        self._prepared = False
        self._operations: List[dict] = []

    async def run_cycle(self, *, sleep: bool = True) -> Optional[Dict[str, Any]]:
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

        stats = await self._process_items(items, probe_item)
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
        if sleep:
            await asyncio.sleep(self.sleep_seconds)
        return payload

    async def run_until_idle(self) -> None:
        while True:
            result = await self.run_cycle()
            if result is None or not result.get('active'):
                break

    async def _prepare(self) -> None:
        if not self._prepared:
            self._prepared = True

    async def _get_unprocessed(self) -> List[dict]:
        sql = (
            f"SELECT article_id, pmcid FROM {PUBMED_ARTICLES_TABLE} "
            "WHERE ready = FALSE "
            "AND original_tar_storage_id IS NULL "
            "AND pmcid IS NOT NULL "
            "AND pmcid != '' "
            "ORDER BY article_id ASC LIMIT %s"
        )
        return await query(sql, (self.batch_size,))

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
                {'type': 'pubmed_tar', 'pmcid': probe.get('pmcid')},
            )
            print(
                "[Dryrun] 🔍 Probing PubMed TAR download for PMCID {pmcid} (article_id {article_id})."
                .format(
                    pmcid=probe.get('pmcid'),
                    article_id=probe.get('article_id'),
                )
            )
        elif GlobalConfig.DRYRUN:
            self._record_operation(
                'dryrun_probe',
                None,
                {'type': 'pubmed_tar', 'warning': 'no_records_available'},
            )
            print(
                "[Dryrun] ⚠️ Unable to select PubMed TAR probe candidate (no records available).")
        return probe

    async def _sample_probe_item(self) -> Optional[dict]:
        sql_candidates = [
            (
                f"SELECT article_id, pmcid FROM {PUBMED_ARTICLES_TABLE} "
                "TABLESAMPLE SYSTEM (0.5) "
                "WHERE pmcid IS NOT NULL AND pmcid != '' "
                "LIMIT 1"
            ),
            (
                f"SELECT article_id, pmcid FROM {PUBMED_ARTICLES_TABLE} "
                "ORDER BY article_id DESC LIMIT 1"
            ),
        ]
        for sql in sql_candidates:
            rows = await query(sql)
            if rows:
                return rows[0]
        return None

    async def _process_items(self, items: List[dict], probe_item: Optional[dict]) -> TarFetchStats:
        processed = 0
        downloaded = 0
        skipped = 0
        errors = 0
        hash_source = json_dumps(items)
        task_hash = hashlib.sha256(
            hash_source.encode('utf-8')).hexdigest()[:16]
        with tempfile.TemporaryDirectory(suffix=f'-{task_hash}') as tmpdir:
            for record in items:
                processed += 1
                article_id = record.get('article_id')
                if not GlobalConfig.DRYRUN:
                    print(f'✨ Processing record: {article_id}')
                try:
                    await self._process_single(
                        record,
                        tmpdir,
                        dryrun_probe=GlobalConfig.DRYRUN and probe_item is not None and record is probe_item,
                    )
                    downloaded += 1
                except Exception as exc:  # pragma: no cover - defensive guard
                    message = str(exc)
                    if message in {ERR_NO_PMCID, ERR_TAR_NOT_FOUND}:
                        print(f'⚠️ Skipping {article_id}: {message}')
                        skipped += 1
                        if not GlobalConfig.DRYRUN:
                            await self._update_origin(article_id, '')
                        continue
                    print(f'❌ Error handling {article_id}: {message}')
                    errors += 1
                    if not GlobalConfig.DRYRUN:
                        await self._update_origin(article_id, '')
                    raise
        return TarFetchStats(processed, downloaded, skipped, errors)

    async def _process_single(self, record: dict, tmpdir: str, *, dryrun_probe: bool = False) -> None:
        article_id = record['article_id']
        pmcid = self._normalize_pmcid(record.get('pmcid'))
        if not pmcid:
            raise RuntimeError(ERR_NO_PMCID)
        rel_path = self._build_rel_path(pmcid)
        tar_url = self._build_tar_url(rel_path)
        s3_key = get_address_by_key(SUB_DIR_TAR, rel_path)
        if GlobalConfig.DRYRUN:
            self._record_operation(
                'update_origin_tar',
                {'article_id': article_id},
                {'pmcid': pmcid, 's3_key': s3_key,
                    'tar_url': tar_url, 'article_id': article_id},
            )
            if not dryrun_probe:
                return
            self._dryrun_download_tar(pmcid, tar_url, tmpdir)
            self._record_operation(
                'simulate_update_origin_tar',
                {'article_id': article_id},
                {
                    'table': PUBMED_ARTICLES_TABLE,
                    'pmcid': pmcid,
                    'article_id': article_id,
                    'planned_original_tar_storage_id': s3_key,
                    'sql': self._format_update_sql(article_id, s3_key),
                },
            )
            return

        local_path = os.path.join(tmpdir, f'{pmcid}.tar.gz')
        await asyncio.to_thread(self._download_tar, tar_url, local_path)
        print(f'✅ Downloaded {tar_url} => {local_path}')
        origin_storage_id = await asyncio.to_thread(
            upload_file, local_path, s3_key, REDACTED
        )
        print(f'✅ Uploaded to S3: {origin_storage_id}')
        await self._update_origin(article_id, origin_storage_id)

    async def _update_origin(self, article_id: int, storage_id: str) -> None:
        await execute(
            f"UPDATE {PUBMED_ARTICLES_TABLE} "
            "SET original_tar_storage_id = %s "
            "WHERE article_id = %s",
            (storage_id or '', article_id),
        )
        if not GlobalConfig.DRYRUN:
            print(
                f"🔥 Updated record {article_id} with TAR storage {storage_id or ''}")

    @staticmethod
    def _normalize_pmcid(raw: Any) -> Optional[str]:
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        text = text.upper()
        if text.startswith('PMCID:'):
            text = text.split(':', 1)[1].strip()
        if not text.startswith('PMC'):
            digits_only = ''.join(ch for ch in text if ch.isdigit())
            if digits_only:
                text = f'PMC{digits_only}'
            else:
                return None
        digits = ''.join(ch for ch in text if ch.isdigit())
        if not digits:
            return None
        return f'PMC{digits}'

    @staticmethod
    def _build_rel_path(pmcid: str) -> str:
        digest = hashlib.md5(pmcid.encode('utf-8')).hexdigest()
        return os.path.join(digest[:2], digest[2:4], f'{pmcid}.tar.gz')

    @staticmethod
    def _build_tar_url(rel_path: str) -> str:
        normalized = rel_path.replace(os.sep, '/')
        url = f'{TAR_BASE_URL}/{normalized}'
        print(f'🔗 TAR URL: {url}')
        return url

    def _download_tar(self, url: str, destination: str) -> None:
        try:
            response = requests.get(
                url,
                headers=HEADERS,
                stream=True,
                timeout=self.request_timeout,
            )
        except requests.RequestException as exc:
            raise RuntimeError(
                f'Network error fetching tarball: {exc}') from exc
        if response.status_code == 404:
            raise RuntimeError(ERR_TAR_NOT_FOUND)
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            raise RuntimeError(f'HTTP error fetching tarball: {exc}') from exc
        with open(destination, 'wb') as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    handle.write(chunk)

    def _record_operation(self, action: str, meta: Optional[dict], detail: Optional[dict] = None) -> None:
        if not GlobalConfig.DRYRUN:
            return
        record: Dict[str, Any] = {'action': action}
        if meta:
            if meta.get('article_id') is not None:
                record['article_id'] = str(meta['article_id'])
            elif meta.get('id') is not None:
                record['id'] = str(meta['id'])
        if detail is not None:
            record['detail'] = detail
        self._operations.append(record)

    def _consume_operations(self) -> List[dict]:
        if not self._operations:
            return []
        ops = list(self._operations)
        self._operations.clear()
        return ops

    def _dryrun_download_tar(self, pmcid: str, tar_url: str, tmpdir: str) -> None:
        local_path = os.path.join(tmpdir, f'dryrun-{pmcid}.tar.gz')
        print(
            "[Dryrun] ⬇️ Attempting PubMed TAR download for {pmcid} from {url}."
            .format(pmcid=pmcid, url=tar_url)
        )
        try:
            self._download_tar(tar_url, local_path)
            print(f'[Dryrun] ✅ Downloaded TAR: {tar_url}')
        finally:
            try:
                os.remove(local_path)
            except OSError:
                pass

    @staticmethod
    def _format_update_sql(article_id: int, s3_key: str) -> str:
        return (
            f"UPDATE {PUBMED_ARTICLES_TABLE} SET original_tar_storage_id = '{s3_key}' "
            f"WHERE article_id = {article_id};"
        )

# ---------------------------------------------------------------------------
# MedPub OAI harvesting


MEDPUB_DATASET = 'medpub'
PROGRESS_TABLE = 'ts_medpub_oai_progress'
OAI_ENDPOINT = 'https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh/'
METADATA_PREFIX = 'pmc_fm'
HARVEST_START_DATE = date(2025, 1, 1)
REQUEST_TIMEOUT = (10, 60)
SLEEP_SECONDS = 10
PUBMED_ARTICLES_TABLE = 'pubmed.ts_pubmed_articles'

OAI_NS = {'oai': 'http://www.openarchives.org/OAI/2.0/'}
XML_NS = 'http://www.w3.org/XML/1998/namespace'
XLINK_NS = 'http://www.w3.org/1999/xlink'


@dataclass
class MedpubRecord:
    id: int
    title: str
    abstract: str
    journal: str
    authors: List[str]
    isbn: str
    pub_date_year: Optional[int]
    language: str
    country: str
    publication_types: List[str]
    mesh_headings: List[dict]
    chemicals: List[dict]
    article_ids: List[dict]
    article_ids_flat: Dict[str, str]
    keywords: List[dict] = field(default_factory=list)
    history: List[dict] = field(default_factory=list)
    funding: List[dict] = field(default_factory=list)
    permissions: List[dict] = field(default_factory=list)
    supplementary_materials: List[dict] = field(default_factory=list)
    sections: List[dict] = field(default_factory=list)
    processing_meta: Dict[str, str] = field(default_factory=dict)
    authors_raw: List[dict] = field(default_factory=list)
    categories: List[str] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    journal_meta: Dict[str, Any] = field(default_factory=dict)
    pub_dates: Dict[str, str] = field(default_factory=dict)


def _collect_journal_meta(front: ET.Element, ns: Dict[str, str]) -> Dict[str, Any]:
    meta = {}
    jm = front.find('j:journal-meta', ns)
    if jm is None:
        return meta

    nlm_ta = None
    for jid in jm.findall('j:journal-id', ns):
        jid_type = jid.get('journal-id-type')
        if jid_type == 'nlm-ta':
            nlm_ta = _extract_text(jid)
            break
        elif jid_type == 'iso-abbrev' and not nlm_ta:
            nlm_ta = _extract_text(jid)
    if nlm_ta:
        meta['nlm_ta'] = nlm_ta

    meta['title'] = _extract_text(jm.find('j:journal-title-group/j:journal-title', ns))

    for issn in jm.findall('j:issn', ns):
        pub_type = issn.get('pub-type')
        val = _extract_text(issn)
        if pub_type == 'epub':
            meta['issn_epub'] = val
        elif pub_type == 'ppub':
            meta['issn_ppub'] = val

    pid_node = jm.find('j:journal-id[@journal-id-type="publisher-id"]', ns)
    if pid_node is not None:
        meta['publisher_id'] = _extract_text(pid_node)

    return meta


def _collect_counts(article_meta: ET.Element, ns: Dict[str, str]) -> Dict[str, int]:
    counts = {}
    counts_node = article_meta.find('j:counts', ns)
    if counts_node is not None:
        mapping = {
            'j:page-count': 'page_cnt',
            'j:fig-count': 'fig_cnt',
            'j:table-count': 'table_cnt',
            'j:equation-count': 'eq_cnt',
            'j:ref-count': 'ref_cnt'
        }
        for tag, key in mapping.items():
            node = counts_node.find(tag, ns)
            if node is not None:
                val = node.get('count')
                if val and val.isdigit():
                    counts[key] = int(val)
    return counts


def _collect_pub_date(article_meta: ET.Element, ns: Dict[str, str]) -> Dict[str, str]:
    dates = {}
    for pd in article_meta.findall('j:pub-date', ns):
        pub_type = pd.get('pub-type')
        if not pub_type:
            continue

        year = _extract_text(pd.find('j:year', ns))
        month = _extract_text(pd.find('j:month', ns))
        day = _extract_text(pd.find('j:day', ns))

        if year and year.isdigit():
            parts = [year]
            if month:
                parts.append(month.zfill(2) if month.isdigit() else month)
                if day:
                    parts.append(day.zfill(2) if day.isdigit() else day)
            dates[pub_type] = "-".join(parts)

    return dates


def _collect_categories(article_meta: ET.Element, ns: Dict[str, str]) -> List[str]:
    categories: List[str] = []
    for subj_group in article_meta.findall('j:article-categories/j:subj-group', ns):
        if subj_group.get('subj-group-type') == 'heading':
            for subject in subj_group.findall('j:subject', ns):
                text = _extract_text(subject)
                if text:
                    categories.append(text)
    return categories


def _normalize_whitespace(value: str) -> str:
    return ' '.join(value.split()) if value else ''


def _extract_text(node: Optional[ET.Element]) -> str:
    if node is None:
        return ''
    return _normalize_whitespace(''.join(node.itertext()))


def _collect_namespace(article_node: ET.Element) -> Dict[str, str]:
    tag = article_node.tag
    if tag.startswith('{') and '}' in tag:
        uri = tag[1:tag.index('}')]
        return {'j': uri}
    return {'j': ''}


def _collect_affiliations(article_meta: ET.Element, ns: Dict[str, str]) -> Dict[str, str]:
    affiliations: Dict[str, str] = {}
    for aff in article_meta.findall('j:aff', ns):
        aff_id = aff.get('id') or ''
        parts: List[str] = []
        for child in list(aff):
            if child.tag.endswith('label'):
                continue
            text = _extract_text(child)
            if text:
                parts.append(text)
        if not parts:
            text = _extract_text(aff)
            if text:
                parts.append(text)
        text_value = _normalize_whitespace(', '.join(parts))
        if text_value:
            if aff_id:
                affiliations[aff_id] = text_value
            else:
                affiliations.setdefault('', text_value)
    return affiliations


def _collect_authors(article_meta: ET.Element, ns: Dict[str, str], affiliations: Dict[str, str]) -> List[str]:
    authors: List[str] = []
    for contrib in article_meta.findall('j:contrib-group/j:contrib', ns):
        contrib_type = contrib.get('contrib-type')
        if contrib_type and contrib_type != 'author':
            continue
        name_node = contrib.find('j:name', ns)
        surname = _extract_text(name_node.find(
            'j:surname', ns)) if name_node is not None else ''
        given = _extract_text(name_node.find(
            'j:given-names', ns)) if name_node is not None else ''
        suffix = _extract_text(name_node.find(
            'j:suffix', ns)) if name_node is not None else ''
        name_parts = [part for part in (given, surname) if part]
        name = ' '.join(name_parts)
        if suffix:
            name = f"{name}, {suffix}" if name else suffix
        if not name:
            name = _extract_text(contrib.find('j:string-name', ns))
        if not name:
            continue
        aff_ids = [xref.get('rid') for xref in contrib.findall(
            'j:xref[@ref-type=\"aff\"]', ns) if xref.get('rid')]
        aff_texts: List[str] = []
        for aff_id in aff_ids:
            text = affiliations.get(aff_id)
            if text and text not in aff_texts:
                aff_texts.append(text)
        if not aff_texts and '' in affiliations:
            aff_texts.append(affiliations[''])
        if aff_texts:
            authors.append(f"{name} ({'; '.join(aff_texts)})")
        else:
            authors.append(name)
    return authors


def _collect_raw_authors(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    authors: List[dict] = []

    # 1. Collect potential emails from author-notes/corresp if not in contrib
    # This is a bit heuristic, but common in PMC
    corresp_emails: Dict[str, str] = {}
    author_notes = article_meta.find('j:author-notes', ns)
    if author_notes is not None:
        for corresp in author_notes.findall('j:corresp', ns):
            # identifier might be id or via label?
            # heuristic: just collect all emails found in corresp?
            # Or map by id if possible.
            # Many times corresp="yes" in contrib tags it, but link is weak.
            # For now, let's rely on contrib-based extraction + check global corresp map if needed?
            # Actually, simplest is to extract what's strictly associated.
            pass

    index = 0
    for contrib in article_meta.findall('j:contrib-group/j:contrib', ns):
        contrib_type = contrib.get('contrib-type')
        if contrib_type and contrib_type != 'author':
            continue

        index += 1

        # Name
        name_node = contrib.find('j:name', ns)
        surname = _extract_text(
            name_node.find('j:surname', ns)) if name_node is not None else ''
        given = _extract_text(
            name_node.find('j:given-names', ns)) if name_node is not None else ''

        # Fallback to string-name if structured name is missing
        if not surname and not given:
            string_name = _extract_text(contrib.find('j:string-name', ns))
            if string_name:
                surname = string_name # Put full name in surname? or split?
                # User schema has surname_raw / given_raw.
                # Let's just create a raw_json entry for string_name and leave fields empty or best effort.
                pass

        # Affiliations
        aff_ids = [xref.get('rid') for xref in contrib.findall(
            'j:xref[@ref-type=\"aff\"]', ns) if xref.get('rid')]
        # Unique and sorted
        aff_ids = sorted(list(set(aff_ids)))

        # ORCID
        orcid = ''
        for cid in contrib.findall('j:contrib-id', ns):
            if cid.get('contrib-id-type') == 'orcid':
                orcid = _extract_text(cid)
                break

        # Emails
        emails: List[str] = []
        for email_node in contrib.findall('j:email', ns):
            em = _extract_text(email_node)
            if em:
                emails.append(em)

        # Corresponding
        is_corresponding = contrib.get('corresp') == 'yes'

        # Equal contrib
        equal_contrib = False
        # Check explicit role
        for role in contrib.findall('j:role', ns):
            if role.get('equal-contrib') == 'yes':
                equal_contrib = True
                break

        # Addresses / URI
        uri = _extract_text(contrib.find('j:uri', ns))
        if not uri:
            uri_node = contrib.find('j:address/j:uri', ns)
            if uri_node is not None:
                uri = _extract_text(uri_node)

        # Degrees
        degrees: List[str] = []
        for deg in contrib.findall('j:degrees', ns):
            d = _extract_text(deg)
            if d:
                degrees.append(d)

        raw_json = {
            'surname': surname,
            'given-names': given,
            'aff_ids': aff_ids,
            'orcid': orcid,
            'emails': emails,
            'corresp': is_corresponding,
            'equal_contrib': equal_contrib,
            'degrees': degrees,
            'uri': uri
        }

        authors.append({
            'author_idx': index,
            'surname_raw': surname,
            'given_raw': given,
            'email_raw': emails[0] if emails else None,
            'phones_raw': [],
            'equal_contrib': equal_contrib,
            'aff_ids_raw': aff_ids,
            'raw_json': raw_json,
            # 'trans_surname_raw': None,
            # 'trans_given_raw': None,
            # 'trans_lang': None,
            'degrees': degrees,
            'orcid': orcid,
            'uri': uri,
            'corresponding': is_corresponding
        })

    return authors


def _extract_country(article_meta: ET.Element, ns: Dict[str, str]) -> str:
    for country_node in article_meta.findall('j:aff/j:country', ns):
        text = _extract_text(country_node)
        if text:
            return text
    return ''


def _extract_issn(front: ET.Element, ns: Dict[str, str]) -> str:
    issn_nodes = front.findall('j:journal-meta/j:issn', ns)
    if not issn_nodes:
        return ''
    preferred: Optional[ET.Element] = None
    for node in issn_nodes:
        if node.get('pub-type') == 'ppub':
            preferred = node
            break
    if preferred is None:
        preferred = issn_nodes[0]
    return _extract_text(preferred)


def _format_pub_date(date_node: ET.Element, ns: Dict[str, str]) -> str:
    year = _extract_text(date_node.find('j:year', ns))
    month = _extract_text(date_node.find('j:month', ns))
    day = _extract_text(date_node.find('j:day', ns))
    if month and len(month) == 1:
        month = month.zfill(2)
    if day and len(day) == 1:
        day = day.zfill(2)
    if year and month and day:
        return f"{year}-{month}-{day}"
    if year and month:
        return f"{year}-{month}"
    if year:
        return year
    return ''


def _extract_pub_date(article_meta: ET.Element, ns: Dict[str, str]) -> str:
    pub_dates = article_meta.findall('j:pub-date', ns)
    if not pub_dates:
        return ''
    priority = ['epub', 'ppub']
    for pub_type in priority:
        for node in pub_dates:
            if node.get('pub-type') == pub_type:
                formatted = _format_pub_date(node, ns)
                if formatted:
                    return formatted
    for node in pub_dates:
        formatted = _format_pub_date(node, ns)
        if formatted:
            return formatted
    return ''


def _extract_abstract(article_meta: ET.Element, ns: Dict[str, str]) -> str:
    abstract_nodes = article_meta.findall('j:abstract', ns)
    paragraphs: List[str] = []
    for abstract_node in abstract_nodes:
        section_paragraphs = []
        for p_node in abstract_node.findall('j:p', ns):
            text = _extract_text(p_node)
            if text:
                section_paragraphs.append(text)
        if not section_paragraphs:
            text = _extract_text(abstract_node)
            if text:
                section_paragraphs.append(text)
        paragraphs.extend(section_paragraphs)
    return '\n\n'.join(paragraphs)


def _normalize_id_type(raw_type: str) -> str:
    mapping = {
        'pmc': 'pmc',
        'pmcid': 'pmc',
        'publisher-id': 'publisher',
        'doi': 'doi',
        'pmid': 'pmid',
        'manuscript-id': 'manuscript',
    }
    raw_type = raw_type.lower()
    return mapping.get(raw_type, raw_type)


def _collect_article_ids(article_ids_node: ET.Element, ns: Dict[str, str]) -> Tuple[List[dict], Dict[str, str]]:
    article_ids: List[dict] = []
    article_ids_flat: Dict[str, str] = {}
    for article_id_node in article_ids_node.findall('j:article-id', ns):
        id_type = _normalize_id_type(article_id_node.get(
            'pub-id-type') or article_id_node.get('id-type') or '')
        value = _extract_text(article_id_node)
        if not id_type or not value:
            continue
        entry = {'IdType': id_type, 'Value': value}
        if id_type not in article_ids_flat:
            article_ids_flat[id_type] = value
        article_ids.append(entry)
    return article_ids, article_ids_flat


def _collect_mesh_headings(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    mesh_headings: List[dict] = []
    for descriptor in article_meta.findall('j:mesh-heading-list/j:mesh-heading', ns):
        descriptor_name = _extract_text(
            descriptor.find('j:descriptor-name', ns))
        if not descriptor_name:
            continue
        qualifier_nodes = descriptor.findall('j:qualifier-name', ns)
        qualifiers = [_extract_text(node)
                      for node in qualifier_nodes if _extract_text(node)]
        mesh_headings.append({
            'DescriptorName': descriptor_name,
            'Qualifiers': qualifiers,
        })
    return mesh_headings


def _collect_chemicals(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    chemicals: List[dict] = []
    for chemical_node in article_meta.findall('j:chemical-list/j:chemical', ns):
        name = _extract_text(chemical_node.find('j:name-of-substance', ns))
        registry = _extract_text(chemical_node.find('j:registry-number', ns))
        if name:
            chemicals.append({
                'Name': name,
                'RegistryNumber': registry,
            })
    return chemicals


def _collect_publication_types(article_meta: ET.Element, ns: Dict[str, str]) -> List[str]:
    pub_types: List[str] = []
    for pub_type in article_meta.findall('j:pub-type', ns):
        text = _extract_text(pub_type)
        if text:
            pub_types.append(text)
    return pub_types


def _collect_language(article_meta: ET.Element) -> str:
    lang = article_meta.get(f'{{{XML_NS}}}lang')
    return lang or ''


def _collect_country_from_affiliations(affiliations: Dict[str, str]) -> str:
    for text in affiliations.values():
        match = re.search(r'([A-Z][A-Z])$', text)
        if match:
            return match.group(1)
    return ''


def _collect_pub_date_year(pub_date: str) -> Optional[int]:
    match = re.match(r'^(\d{4})', pub_date)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


async def fetch_existing_identifiers(pmc_ids: List[str], pm_ids: List[str]) -> Tuple[set, set]:
    conditions: List[str] = []
    params = []
    if pmc_ids:
        conditions.append('pmcid = ANY(%s)')
        params.append(pmc_ids)
    if pm_ids:
        conditions.append('pmid = ANY(%s)')
        params.append(pm_ids)
    if not conditions:
        return set(), set()
    sql = f"SELECT pmcid, pmid FROM {PUBMED_ARTICLES_TABLE} WHERE " + \
        ' OR '.join(conditions)
    rows = await query(sql, tuple(params))
    existing_pmcids = set()
    existing_pmids = set()
    for row in rows:
        pmcid = row.get('pmcid')
        pmid = row.get('pmid')
        if pmcid:
            existing_pmcids.add(str(pmcid))
        if pmid:
            existing_pmids.add(str(pmid))
    return existing_pmcids, existing_pmids


def extract_identifiers(record: MedpubRecord) -> Tuple[str, Optional[str]]:
    article_ids = record.article_ids_flat or {}
    pmcid = article_ids.get('pmc') or article_ids.get(
        'pmcid') or article_ids.get('pmcid-ver')
    if pmcid:
        pmcid = pmcid.split('.')[0].strip()
        if pmcid.upper().startswith('PMC'):
            pmcid = pmcid[3:]
    if not pmcid:
        pmcid = str(record.id)
    pmid = article_ids.get('pmid')
    if pmid:
        pmid = pmid.strip()
    return pmcid, pmid


def build_dates_json(record: MedpubRecord) -> Optional[Dict[str, str]]:
    result = {
        entry['type']: entry['value']
        for entry in record.history
        if entry.get('type') and entry.get('value')
    }
    if record.pub_dates:
        result.update(record.pub_dates)
    return result or None


def build_subjects_json(record: MedpubRecord) -> Optional[Dict[str, list]]:
    subjects: Dict[str, list] = {}
    if record.sections:
        subjects['sections'] = record.sections
    if record.mesh_headings:
        subjects['mesh_headings'] = record.mesh_headings
    if record.publication_types:
        subjects['publication_types'] = record.publication_types
    if record.chemicals:
        subjects['chemicals'] = record.chemicals
    if record.categories:
        subjects['heading'] = record.categories
    return subjects or None


def build_keywords(record: MedpubRecord) -> Optional[List[str]]:
    keywords: List[str] = []
    for group in record.keywords:
        keywords.extend(group.get('keywords', []))
    return keywords or None


def build_funding(record: MedpubRecord) -> tuple[Optional[List[str]], Optional[List[dict]]]:
    statements = [item.get('statement')
                  for item in record.funding if item.get('statement')]
    funders = record.funding if record.funding else None
    return (statements or None, funders)


def build_permissions(
    record: MedpubRecord,
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str], Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    if not record.permissions:
        extras = record.processing_meta or {}
        return (None, None, None, None, None, None, extras or None)
    primary = record.permissions[0]
    license_text = primary.get('license_text')
    license_href = primary.get('href')
    license_type = primary.get('type')
    copyright_statement = primary.get('copyright_statement')
    copyright_year = primary.get('copyright_year')
    holder = primary.get('copyright_statement')
    extras_payload = {
        'permissions': record.permissions,
        'processing_meta': record.processing_meta,
    }
    return (
        license_text,
        license_href,
        license_type,
        copyright_statement,
        copyright_year,
        holder,
        extras_payload,
    )


def build_article_payload(record: MedpubRecord) -> Dict[str, Any]:
    article_ids = record.article_ids_flat or {}
    pmcid, pmid = extract_identifiers(record)
    doi = article_ids.get('doi')
    publisher_id_raw = article_ids.get(
        'publisher-id') or article_ids.get('publisher')
    article_type_raw = record.processing_meta.get(
        'article_type') if record.processing_meta else None
    keywords = build_keywords(record)
    if record.chemicals:
        for chem in record.chemicals:
            if chem.get('Name'):
                keywords.append(chem['Name'])

    dates_json = build_dates_json(record)
    subjects_json = build_subjects_json(record)
    funding_statements, funders_json = build_funding(record)
    (
        license_text,
        license_href,
        license_type,
        copyright_statement,
        copyright_year,
        holder,
        permissions_extras,
    ) = build_permissions(record)
    supplementary_json = record.supplementary_materials or []
    stored_files_json = record.processing_meta.get(
        'stored_files', []) if record.processing_meta else []
    self_uris_json = record.processing_meta.get(
        'self_uris', []) if record.processing_meta else []
    return {
        'pmid': pmid,
        'pmcid': pmcid,
        'doi': doi,
        'publisher_id_raw': publisher_id_raw,
        'article_type_raw': article_type_raw,
        'title': record.title,
        'journal': record.journal,
        'abstract': record.abstract,
        'pub_date': record.pub_dates.get('epub') or record.pub_dates.get('ppub') or '',
        'pub_year': record.pub_date_year,
        'dates_json': dates_json,
        'language': record.language,
        'country': record.country,
        'isbn': record.isbn,
        'pub_type': record.publication_types,
        'subjects_json': subjects_json,
        'keywords': keywords,
        'funding_statements': funding_statements,
        'funders_json': funders_json,
        'license_text': license_text,
        'license_href': license_href,
        'license_type': license_type,
        'copyright_statement': copyright_statement,
        'copyright_year': copyright_year,
        'holder': holder,
        'permissions_extras': permissions_extras,
        'supplementary_json': supplementary_json,
        'stored_files_json': stored_files_json,
        'self_uris_json': self_uris_json,
        'authors_json': record.authors,
        'article_authors': record.authors_raw,
        'mesh_headings': record.mesh_headings,
        'chemicals': record.chemicals,
        'article_ids_json': record.article_ids,
        'history_json': record.history,
        'funding_map': record.funding,
        'permissions_json': record.permissions,
        'raw_record_xml': '',  # Placeholder as raw XML is not currently in MedpubRecord
    }


async def insert_pubmed_article(payload: Dict[str, Any]) -> None:
    columns = [
        'pmid',
        'pmcid',
        'doi',
        'publisher_id_raw',
        'article_type_raw',
        'title',
        'dates_json',
        'subjects_json',
        'keywords',
        'funding_statements',
        'funders_json',
        'license_text',
        'license_href',
        'license_type',
        'copyright_statement',
        'copyright_year',
        'holder',
        'permissions_extras',
        'supplementary_json',
        'stored_files_json',
        'self_uris_json',
        'processing_status',
        'ready',
    ]
    placeholders = ', '.join(['%s'] * len(columns))
    values = [
        payload.get('pmid'),
        payload.get('pmcid'),
        payload.get('doi'),
        payload.get('publisher_id_raw'),
        payload.get('article_type_raw'),
        payload.get('title'),
        Jsonb(payload.get('dates_json')) if payload.get(
            'dates_json') else None,
        Jsonb(payload.get('subjects_json')) if payload.get(
            'subjects_json') else None,
        payload.get('keywords'),
        payload.get('funding_statements'),
        Jsonb(payload.get('funders_json')) if payload.get(
            'funders_json') else None,
        payload.get('license_text'),
        payload.get('license_href'),
        payload.get('license_type'),
        payload.get('copyright_statement'),
        payload.get('copyright_year'),
        payload.get('holder'),
        Jsonb(payload.get('permissions_extras')) if payload.get(
            'permissions_extras') else None,
        Jsonb(payload.get('supplementary_json')) if payload.get(
            'supplementary_json') else Jsonb([]),
        Jsonb(payload.get('stored_files_json')) if payload.get(
            'stored_files_json') else Jsonb([]),
        Jsonb(payload.get('self_uris_json')) if payload.get(
            'self_uris_json') else Jsonb([]),
        'harvested',
        False,
    ]
    sql = f"INSERT INTO {PUBMED_ARTICLES_TABLE} ({', '.join(columns)}) VALUES ({placeholders})"
    await execute(sql, tuple(values))


def _collect_keywords(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    keywords: List[dict] = []
    for group in article_meta.findall('j:kwd-group', ns):
        group_type = group.get(
            'kwd-group-type') or group.get(f'{{{XML_NS}}}lang') or ''
        entries = [_extract_text(kwd) for kwd in group.findall('j:kwd', ns)]
        entries = [kw for kw in entries if kw]
        if entries:
            keywords.append({
                'type': group_type,
                'keywords': entries,
            })
    return keywords


def _collect_history_dates(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    history: List[dict] = []
    for date_node in article_meta.findall('j:history/j:date', ns):
        date_type = date_node.get('date-type') or ''
        value = _format_pub_date(date_node, ns)
        if value:
            history.append({
                'type': date_type,
                'value': value,
            })
    return history


def _collect_funding_info(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    funding: List[dict] = []
    for funding_group in article_meta.findall('j:funding-group', ns):
        statement = _extract_text(
            funding_group.find('j:funding-statement', ns))
        award_groups = funding_group.findall('j:award-group', ns)
        if not award_groups and statement:
            funding.append(
                {'statement': statement, 'funder_names': [], 'award_ids': []})
            continue
        for award_group in award_groups:
            funder_names = [_extract_text(
                node) for node in award_group.findall('j:funder-name', ns)]
            funder_names = [name for name in funder_names if name]
            award_ids = [_extract_text(
                node) for node in award_group.findall('j:award-id', ns)]
            award_ids = [award for award in award_ids if award]
            funding.append({
                'statement': statement,
                'funder_names': funder_names,
                'award_ids': award_ids,
            })
    return funding


def _collect_permissions(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    permissions: List[dict] = []
    permissions_root = article_meta.find('j:permissions', ns)
    if permissions_root is None:
        return permissions
    copyright_statement = _extract_text(
        permissions_root.find('j:copyright-statement', ns))
    copyright_year = _extract_text(
        permissions_root.find('j:copyright-year', ns))
    for license_node in permissions_root.findall('j:license', ns):
        href = license_node.get(f'{{{XLINK_NS}}}href')
        license_text = _extract_text(license_node)
        permissions.append({
            'href': href,
            'type': license_node.get('license-type') or '',
            'license_text': license_text,
            'copyright_statement': copyright_statement,
            'copyright_year': copyright_year,
        })
    if not permissions and (copyright_statement or copyright_year):
        permissions.append({
            'href': None,
            'type': '',
            'license_text': '',
            'copyright_statement': copyright_statement,
            'copyright_year': copyright_year,
        })
    return permissions


def _collect_supplementary_materials(article: ET.Element, ns: Dict[str, str]) -> List[dict]:
    materials: List[dict] = []
    for sup in article.findall('j:supplementary-material', ns):
        label = _extract_text(sup.find('j:label', ns))
        caption = _extract_text(sup.find('j:caption', ns))
        href = sup.get(f'{{{XLINK_NS}}}href')
        materials.append({
            'id': sup.get('id') or '',
            'label': label,
            'caption': caption,
            'href': href,
        })
    return materials


def _get_best_pub_date(pub_dates: Dict[str, str]) -> Optional[dict]:
    if not pub_dates:
        return None

    # Priority: pub, epub, others
    priority = {'pub': 1, 'epub': 2}

    candidates = []
    for dtype, dstr in pub_dates.items():
        if not dstr:
            continue
        prio = priority.get(dtype, 3)
        candidates.append((prio, dtype, dstr))

    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0])
    best = candidates[0]
    dtype, dstr = best[1], best[2]

    # Parse YYYY-MM-DD
    parts = dstr.split('-')
    year, month, day = 0, 0, 0
    if len(parts) >= 1 and parts[0].isdigit():
        year = int(parts[0])
    if len(parts) >= 2 and parts[1].isdigit():
        month = int(parts[1])
    if len(parts) >= 3 and parts[2].isdigit():
        day = int(parts[2])

    # Calculate derived fields
    yyyymmdd = 0
    year_month = 0
    first_day = None
    last_day = None

    if year > 0:
        if month > 0:
             year_month = year * 100 + month
             if day > 0:
                 yyyymmdd = year_month * 100 + day
                 try:
                    first_day = date(year, month, day)
                    last_day = first_day
                 except ValueError:
                    pass
             else:
                 # Month precision
                 try:
                    first_day = date(year, month, 1)
                    last_day = date(year, month, calendar.monthrange(year, month)[1])
                 except ValueError:
                    pass
        else:
            # Year precision
            try:
                first_day = date(year, 1, 1)
                last_day = date(year, 12, 31)
            except ValueError:
                pass

    return {
        'pub_date_source': dtype,
        'pub_date_year': year,
        'pub_date_year_month': year_month,
        'pub_date_yyyymmdd': yyyymmdd,
        'pub_date_first_day': first_day,
        'pub_date_last_day': last_day,
        'date_month': month,
        'date_day': day
    }


def _collect_sections(body: Optional[ET.Element], ns: Dict[str, str]) -> List[dict]:
    sections: List[dict] = []
    if body is None:
        return sections

    def walk_sections(sec: ET.Element) -> dict:
        title = _extract_text(sec.find('j:title', ns))
        label = _extract_text(sec.find('j:label', ns))
        subsection_nodes = sec.findall('j:sec', ns)
        return {
            'id': sec.get('id') or '',
            'label': label,
            'title': title,
            'subsections': [walk_sections(sub) for sub in subsection_nodes],
        }

    for sec in body.findall('j:sec', ns):
        sections.append(walk_sections(sec))
    return sections


def _collect_processing_meta(proc_node: Optional[ET.Element]) -> Dict[str, str]:
    if proc_node is None:
        return {}
    meta: Dict[str, str] = {}
    for child in list(proc_node):
        tag = child.tag.split('}')[-1]
        meta[tag] = _extract_text(child)
    return meta


class MedpubOAIHarvester(BaseOAIHarvester[MedpubRecord]):
    def __init__(self) -> None:
        super().__init__(
            dataset_name=MEDPUB_DATASET,
            progress_table=PROGRESS_TABLE,
            oai_endpoint=OAI_ENDPOINT,
            harvest_start_date=HARVEST_START_DATE,
            metadata_prefix=METADATA_PREFIX,
            request_timeout=REQUEST_TIMEOUT,
            sleep_seconds=SLEEP_SECONDS,
            logger=logger,
            debug_prefix='MedPubOAI',
        )

    def parse_oai_response(self, xml_text: str) -> Tuple[List[MedpubRecord], Optional[str]]:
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

        records: List[MedpubRecord] = []
        for record_node in list_records.findall('oai:record', OAI_NS):
            header = record_node.find('oai:header', OAI_NS)
            if header is None or header.get('status') == 'deleted':
                continue
            metadata = record_node.find('oai:metadata', OAI_NS)
            if metadata is None:
                continue
            article = None
            for child in list(metadata):
                if child.tag.endswith('article'):
                    article = child
                    break
            if article is None:
                for node in metadata.iter():
                    if node.tag.endswith('article'):
                        article = node
                        break
            if article is None:
                continue
            ns = _collect_namespace(article)
            front = article.find('j:front', ns)
            if front is None:
                continue
            article_meta = front.find('j:article-meta', ns)
            if article_meta is None:
                continue
            article_id_node = None
            for node in article_meta.findall('j:article-id', ns):
                id_type = (node.get('pub-id-type')
                           or node.get('id-type') or '').lower()
                if id_type in ('pmc', 'pmcid'):
                    article_id_node = node
                    break
            if article_id_node is None:
                article_id_node = article_meta.find('j:article-id', ns)
            if article_id_node is None:
                continue
            pmcid_raw = _extract_text(article_id_node)
            if not pmcid_raw:
                continue
            pmcid_str = pmcid_raw.strip()
            if pmcid_str.lower().startswith('pmc'):
                pmcid_str = pmcid_str[3:]
            if not pmcid_str.isdigit():
                continue
            pmcid = int(pmcid_str)

            title = _extract_text(article_meta.find(
                'j:title-group/j:article-title', ns))
            abstract = _extract_abstract(article_meta, ns)
            affiliations = _collect_affiliations(article_meta, ns)
            authors = _collect_authors(article_meta, ns, affiliations)
            authors_raw = _collect_raw_authors(article_meta, ns)
            journal = _extract_text(front.find(
                'j:journal-meta/j:journal-title-group/j:journal-title', ns))
            isbn = _extract_issn(front, ns)
            pub_date_str = _extract_pub_date(article_meta, ns)
            language = _collect_language(article_meta)
            country = _extract_country(
                article_meta, ns) or _collect_country_from_affiliations(affiliations)
            publication_types = _collect_publication_types(article_meta, ns)
            mesh_headings = _collect_mesh_headings(article_meta, ns)
            chemicals = _collect_chemicals(article_meta, ns)
            article_ids, article_ids_flat = _collect_article_ids(
                article_meta, ns)
            pub_date_year = _collect_pub_date_year(pub_date_str)
            keywords = _collect_keywords(article_meta, ns)
            history = _collect_history_dates(article_meta, ns)
            funding = _collect_funding_info(article_meta, ns)
            permissions = _collect_permissions(article_meta, ns)
            supplementary = _collect_supplementary_materials(article, ns)
            categories = _collect_categories(article_meta, ns)
            counts = _collect_counts(article_meta, ns)
            journal_meta = _collect_journal_meta(front, ns)
            pub_dates_map = _collect_pub_date(article_meta, ns)
            body = article.find('j:body', ns)
            sections = _collect_sections(body, ns)
            processing_meta = _collect_processing_meta(
                article.find('j:processing-meta', ns))

            records.append(MedpubRecord(
                id=pmcid,
                title=title,
                abstract=abstract,
                journal=journal,
                authors=authors,
                isbn=isbn,
                pub_date_year=pub_date_year,
                language=language,
                country=country,
                publication_types=publication_types,
                mesh_headings=mesh_headings,
                chemicals=chemicals,
                article_ids=article_ids,
                article_ids_flat=article_ids_flat,
                keywords=keywords,
                history=history,
                funding=funding,
                permissions=permissions,
                supplementary_materials=supplementary,
                sections=sections,
                processing_meta=processing_meta,
                authors_raw=authors_raw,
                categories=categories,
                counts=counts,
                journal_meta=journal_meta,
                pub_dates=pub_dates_map,
            ))

        if GlobalConfig.DRYRUN:
            if records:
                preview = records[:3]
                for record in preview:
                    print('[Dryrun] MedPub record', json.dumps(
                        self.serialize_record(record), ensure_ascii=False))
                if len(records) > len(preview):
                    print(
                        f'[Dryrun] MedPub records fetched: {len(records)} (showing first {len(preview)})')
            else:
                print('[Dryrun] MedPub records fetched: 0')

        resumption_node = list_records.find('oai:resumptionToken', OAI_NS)
        if resumption_node is not None:
            token_text = (resumption_node.text or '').strip()
            if token_text:
                log_fn = logger.debug if GlobalConfig.DRYRUN else logger.info
                log_fn('Received resumption token for MedPub: %s', token_text)
                if GlobalConfig.DRYRUN:
                    print('[Dryrun] Received resumption token', json.dumps({
                        'token': token_text,
                    }, ensure_ascii=False))
                return records, token_text
        if GlobalConfig.DRYRUN:
            print('[Dryrun] Parsed MedPub records', len(records))
        return records, None

    async def persist_records(
        self,
        ds,
        records: List[MedpubRecord],
        operations: Optional[List[dict]] = None,
    ) -> Tuple[int, int]:
        if not records:
            return 0, 0

        pmcid_list: List[str] = []
        pmid_list: List[str] = []
        extracted: List[Tuple[str, Optional[str]]] = []
        for record in records:
            pmcid, pmid = extract_identifiers(record)
            pmcid_list.append(pmcid)
            if pmid:
                pmid_list.append(pmid)
            extracted.append((pmcid, pmid))

        existing_pmcids, existing_pmids = await fetch_existing_identifiers(
            pmcid_list, pmid_list)

        # Identify unique journals in this batch
        unique_journals = {}
        for record in records:
            if record.journal_meta:
                 key = record.journal_meta.get('nlm_ta') or record.journal_meta.get('title')
                 if key:
                     unique_journals[key] = record.journal_meta

        # Resolve Journal IDs
        journal_id_map = {}
        for key, meta in unique_journals.items():
            nlm_ta = meta.get('nlm_ta')
            if not nlm_ta:
                continue

            rows = await query(
                'SELECT journal_id FROM pubmed.ts_pubmed_journals '
                'WHERE nlm_ta = %s',
                (nlm_ta,),
            )
            row = rows[0] if rows else None
            if row:
                journal_id_map[nlm_ta] = row['journal_id']
            else:
                sql_journal = """
                INSERT INTO pubmed.ts_pubmed_journals (nlm_ta, title, issn_epub, issn_ppub, publisher_id)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (nlm_ta) DO UPDATE SET
                    title = EXCLUDED.title,
                    issn_epub = EXCLUDED.issn_epub,
                    issn_ppub = EXCLUDED.issn_ppub,
                    publisher_id = EXCLUDED.publisher_id
                RETURNING journal_id
                """
                try:
                    res = await query(sql_journal, (
                        nlm_ta,
                        meta.get('title'),
                        meta.get('issn_epub'),
                        meta.get('issn_ppub'),
                        meta.get('publisher_id')
                    ))
                    row = res[0] if res else None
                    if row:
                        journal_id_map[nlm_ta] = row['journal_id']
                except Exception as e:
                    logger.warning(f"Failed to upsert journal {nlm_ta}: {e}")

        inserted = 0
        skipped = 0
        for (pmcid, pmid), record in zip(extracted, records):
            if pmcid in existing_pmcids or (pmid and pmid in existing_pmids):
                skipped += 1
                if GlobalConfig.DRYRUN and operations is not None:
                    entry = {'action': 'skip_existing', 'pmcid': pmcid}
                    if pmid:
                        entry['pmid'] = pmid
                    operations.append(entry)
                continue

            try:
                payload = build_article_payload(record)

                journal_id = None
                if record.journal_meta:
                    nta = record.journal_meta.get('nlm_ta')
                    if nta:
                        journal_id = journal_id_map.get(nta)

                if GlobalConfig.DRYRUN:
                    print('[Dryrun] Would insert article', pmcid)
                    if operations is not None:
                        operations.append({'action': 'insert', 'payload': payload})
                    existing_pmcids.add(pmcid)
                    if pmid:
                        existing_pmids.add(pmid)
                    inserted += 1
                    continue

                sql_article = """
                INSERT INTO pubmed.ts_pubmed_articles
                (pmcid, pmid, title, journal_id, isbn,
                 dates_json, subjects_json, keywords,
                 funding_statements, funders_json,
                 license_text, license_href, license_type,
                 copyright_statement, copyright_year, holder,
                 permissions_extras,
                 stored_files_json, self_uris_json, supplementary_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (article_id) DO NOTHING
                RETURNING article_id
                """

                res = await query(sql_article, (
                    payload['pmcid'],
                    payload['pmid'],
                    payload['title'],
                    payload['journal_id'] if 'journal_id' in payload else journal_id,
                    payload['isbn'],
                    Jsonb(payload['dates_json']),
                    Jsonb(payload['subjects_json']),
                    payload['keywords'],
                    payload['funding_statements'],
                    Jsonb(payload['funders_json']),
                    payload['license_text'],
                    payload['license_href'],
                    payload['license_type'],
                    payload['copyright_statement'],
                    payload['copyright_year'],
                    payload['holder'],
                    Jsonb(payload['permissions_extras']),
                    Jsonb(payload['stored_files_json']),
                    Jsonb(payload['self_uris_json']),
                    Jsonb(payload['supplementary_json'])
                ))

                article_id = None
                row = res[0] if res else None
                if row:
                    article_id = row['article_id']
                else:
                    chk = await query(
                        'SELECT article_id FROM pubmed.ts_pubmed_articles '
                        'WHERE pmcid = %s',
                        (pmcid,),
                    )
                    row = chk[0] if chk else None
                    if row:
                        article_id = row['article_id']

                if not article_id:
                    logger.warning(f"Could not resolve article_id for {pmcid}")
                    continue

                if record.authors_raw:
                    author_values = []
                    for auth in record.authors_raw:
                        author_values.append((
                            article_id,
                            auth['author_idx'],
                            auth['surname_raw'],
                            auth['given_raw'],
                            auth['email_raw'],
                            auth['phones_raw'],
                            auth['equal_contrib'],
                            auth['aff_ids_raw'],
                            Jsonb(auth['raw_json']),
                            auth['degrees'],
                            auth['orcid'],
                            auth['uri'],
                            auth['corresponding']
                        ))
                    if author_values:
                        sql_auth = """
                        INSERT INTO pubmed.ts_pubmed_article_authors_raw
                        (article_id, author_idx, surname_raw, given_raw, email_raw, phones_raw, equal_contrib, aff_ids_raw, raw_json, degrees, orcid, uri, corresponding)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (article_id, author_idx) DO UPDATE SET
                        surname_raw = EXCLUDED.surname_raw,
                        given_raw = EXCLUDED.given_raw,
                        email_raw = EXCLUDED.email_raw,
                        phones_raw = EXCLUDED.phones_raw,
                        equal_contrib = EXCLUDED.equal_contrib,
                        aff_ids_raw = EXCLUDED.aff_ids_raw,
                        raw_json = EXCLUDED.raw_json,
                        degrees = EXCLUDED.degrees,
                        orcid = EXCLUDED.orcid,
                        uri = EXCLUDED.uri,
                        corresponding = EXCLUDED.corresponding;
                        """
                        await execute(sql_auth, author_values, batch=True)

                if record.abstract:
                    sql_abs_sec = """
                    INSERT INTO pubmed.ts_pubmed_article_abstract_sections (article_id, order_no, text, lang)
                    VALUES (%s, 1, %s, 'en')
                    ON CONFLICT (article_id, lang, order_no) DO UPDATE SET
                        text = EXCLUDED.text
                    """
                    await execute(sql_abs_sec, (article_id, record.abstract))

                    # [NEW] ts_pubmed_article_abstracts
                    await execute("""
                    INSERT INTO pubmed.ts_pubmed_article_abstracts (article_id, abstract_text)
                    VALUES (%s, %s)
                    ON CONFLICT (article_id) DO UPDATE SET abstract_text = EXCLUDED.abstract_text
                    """, (article_id, record.abstract))

                # [NEW] ts_pubmed_article_categories
                all_cats = set(record.categories or [])
                if record.mesh_headings:
                    for mesh in record.mesh_headings:
                        if 'descriptor_name' in mesh:
                            all_cats.add(mesh['descriptor_name'])
                        if 'qualifier_name' in mesh:
                            all_cats.add(mesh['qualifier_name'])
                if record.keywords:
                    for grp in record.keywords:
                            for kw in grp.get('keywords', []):
                                all_cats.add(kw)
                if all_cats:
                    await execute("""
                    INSERT INTO pubmed.ts_pubmed_article_categories (article_id, categories_flat)
                    VALUES (%s, %s)
                    ON CONFLICT (article_id) DO UPDATE SET categories_flat = EXCLUDED.categories_flat
                    """, (article_id, list(all_cats)))

                # [NEW] ts_pubmed_article_pub_date
                best_date = _get_best_pub_date(record.pub_dates)
                if best_date:
                    await execute("""
                    INSERT INTO pubmed.ts_pubmed_article_pub_date
                    (article_id, pub_date_source, pub_date_year, pub_date_year_month, pub_date_yyyymmdd,
                        pub_date_first_day, pub_date_last_day, date_month, date_day)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (article_id) DO UPDATE SET
                        pub_date_source = EXCLUDED.pub_date_source,
                        pub_date_year = EXCLUDED.pub_date_year,
                        pub_date_year_month = EXCLUDED.pub_date_year_month,
                        pub_date_yyyymmdd = EXCLUDED.pub_date_yyyymmdd,
                        pub_date_first_day = EXCLUDED.pub_date_first_day,
                        pub_date_last_day = EXCLUDED.pub_date_last_day,
                        date_month = EXCLUDED.date_month,
                        date_day = EXCLUDED.date_day
                    """, (
                        article_id,
                        best_date['pub_date_source'],
                        best_date['pub_date_year'],
                        best_date['pub_date_year_month'],
                        best_date['pub_date_yyyymmdd'],
                        best_date['pub_date_first_day'],
                        best_date['pub_date_last_day'],
                        best_date['date_month'],
                        best_date['date_day']
                    ))

                if record.counts:
                    sql_counts = """
                    INSERT INTO pubmed.ts_pubmed_article_counts
                    (article_id, page_cnt, fig_cnt, table_cnt, ref_cnt, eq_cnt)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (article_id) DO UPDATE SET
                        page_cnt = EXCLUDED.page_cnt,
                        fig_cnt = EXCLUDED.fig_cnt,
                        table_cnt = EXCLUDED.table_cnt,
                        ref_cnt = EXCLUDED.ref_cnt,
                        eq_cnt = EXCLUDED.eq_cnt
                    """
                    await execute(sql_counts, (
                        article_id,
                        record.counts.get('page_cnt'),
                        record.counts.get('fig_cnt'),
                        record.counts.get('table_cnt'),
                        record.counts.get('ref_cnt'),
                        record.counts.get('eq_cnt')
                    ))

                if record.mesh_headings:
                    # Ensure table exists
                    await execute("""
                    CREATE TABLE IF NOT EXISTS pubmed.ts_pubmed_mesh_headings (
                        id BIGSERIAL PRIMARY KEY,
                        article_id BIGINT NOT NULL,
                        DescriptorName VARCHAR NOT NULL,
                        DescriptorUI VARCHAR NOT NULL,
                        DescriptorMajor BOOLEAN NOT NULL,
                        QualifierName VARCHAR DEFAULT NULL,
                        QualifierUI VARCHAR DEFAULT NULL,
                        QualifierMajor BOOLEAN DEFAULT NULL,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE INDEX IF NOT EXISTS ts_pubmed_mesh_headings_article_id_index ON pubmed.ts_pubmed_mesh_headings (article_id);
                    CREATE UNIQUE INDEX IF NOT EXISTS ts_pubmed_mesh_headings_unique ON pubmed.ts_pubmed_mesh_headings
                        (article_id, DescriptorName, DescriptorUI, DescriptorMajor, QualifierName, QualifierUI, QualifierMajor);
                    """)

                    mesh_values = []
                    for desc in record.mesh_headings:
                        qualifiers = desc.get('Qualifiers', [])
                        if not qualifiers:
                            qualifiers = [{'QualifierName': None, 'QualifierUI': None, 'MajorTopicYN': None}]

                        d_major = True if desc.get('MajorTopicYN') == 'Y' else False

                        for qual in qualifiers:
                            q_major = None
                            if qual.get('MajorTopicYN') is not None:
                                q_major = True if qual.get('MajorTopicYN') == 'Y' else False

                            mesh_values.append((
                                article_id,
                                desc['DescriptorName'],
                                desc['DescriptorUI'],
                                d_major,
                                qual.get('QualifierName'),
                                qual.get('QualifierUI'),
                                q_major
                            ))

                    if mesh_values:
                        sql_mesh = """
                        INSERT INTO pubmed.ts_pubmed_mesh_headings
                        (article_id, DescriptorName, DescriptorUI, DescriptorMajor, QualifierName, QualifierUI, QualifierMajor)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (article_id, DescriptorName, DescriptorUI, DescriptorMajor, QualifierName, QualifierUI, QualifierMajor) DO NOTHING
                        """
                        await execute(sql_mesh, mesh_values, batch=True)

                existing_pmcids.add(pmcid)
                if pmid:
                    existing_pmids.add(pmid)
                inserted += 1
            except Exception as exc:
                skipped += 1
                logger.warning('Skipping MedPub %s due to %s', record.id, exc)
        return inserted, skipped

    def serialize_record(self, record: MedpubRecord) -> dict:
        return asdict(record)


__all__ = [
    'MedpubOAIHarvester',
    'MedpubRecord',
    'PubMedTarFetcher',
    'fetch_txt',
    'fetch_pdf',
    'fetch_tar',
    'generate_hex_sub_task',
    'ftp_mirror',
    's5_sync',
    'HARVEST_START_DATE',
]
