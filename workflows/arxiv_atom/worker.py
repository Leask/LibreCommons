import json
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import List, Optional, Sequence
from xml.etree import ElementTree as ET

import requests

from lib.config import GlobalConfig
from lib.dataset import init
from lib.psql import execute, query
from lib.utilitas import HEADERS, sha256
from psycopg.errors import UndefinedTable

logger = logging.getLogger(__name__)

ARXIV_DATASET = 'arxiv'
PROGRESS_TABLE = 'ts_arxiv_oai_progress'
OAI_ENDPOINT = 'https://oaipmh.arxiv.org/oai'
HARVEST_START_DATE = date(2025, 1, 1)
REQUEST_TIMEOUT = (10, 60)

DRYRUN_STATE = {
    'completed': set(),  # set[date]
    'tokens': {},        # dict[date, str]
}


def _flush_operations(operations: Optional[List[dict]]) -> None:
    if operations:
        print('Dryrun operations:')
        print(json.dumps(operations, ensure_ascii=False, indent=2))
        operations.clear()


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
        except Exception:
            return None


def _iso_or_none(value: Optional[datetime]) -> Optional[str]:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time()).isoformat()
    return None


def extract_versions(arxiv_node: ET.Element) -> List[str]:
    versions = []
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
    except Exception:
        return None


SLEEP_SECONDS = 10

OAI_NS = {'oai': 'http://www.openarchives.org/OAI/2.0/'}
ARXIV_NS = {'arxiv': 'http://arxiv.org/OAI/arXiv/'}


@dataclass
class HarvestTask:
    harvest_date: date
    resumption_token: str
    completed: bool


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


def record_to_dict(record: ArxivRecord) -> dict:
    data = {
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
    return data


def build_fingerprint(record: ArxivRecord) -> str:
    fingerprint_source = json.dumps(
        record_to_dict(record),
        sort_keys=True,
        ensure_ascii=False,
    )
    return sha256(fingerprint_source)


def ensure_progress_storage(operations: Optional[List[dict]] = None) -> None:
    ddl_sql = f"""
    CREATE TABLE IF NOT EXISTS {PROGRESS_TABLE} (
        dataset VARCHAR NOT NULL,
        harvest_date DATE NOT NULL,
        resumption_token TEXT NOT NULL DEFAULT '',
        completed BOOLEAN NOT NULL DEFAULT FALSE,
        last_attempt_at TIMESTAMP WITHOUT TIME ZONE NULL,
        updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (dataset, harvest_date)
    )
    """.strip()
    if GlobalConfig.DRYRUN:
        if operations is not None:
            operations.append({'action': 'ensure_progress_table', 'sql': ddl_sql})
        return
    execute(ddl_sql)


def _yesterday() -> date:
    return date.today() - timedelta(days=1)


def _to_date(value) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, datetime):
        return value.date()
    return datetime.fromisoformat(str(value)).date()


def load_or_create_task(operations: Optional[List[dict]] = None) -> Optional[HarvestTask]:
    yesterday = _yesterday()
    if GlobalConfig.DRYRUN:
        pending_with_tokens = sorted(
            [
                (day, token)
                for day, token in DRYRUN_STATE['tokens'].items()
                if token and day <= yesterday and day not in DRYRUN_STATE['completed']
            ],
            key=lambda item: item[0],
        )
        if pending_with_tokens:
            day, token = pending_with_tokens[0]
            if operations is not None:
                operations.append({
                    'action': 'dryrun_resume_task',
                    'harvest_date': day.isoformat(),
                    'resumption_token': token,
                })
            return HarvestTask(day, token, False)

        candidate = HARVEST_START_DATE
        while candidate <= yesterday:
            if candidate not in DRYRUN_STATE['completed']:
                if operations is not None:
                    operations.append({
                        'action': 'dryrun_select_task',
                        'harvest_date': candidate.isoformat(),
                    })
                token = DRYRUN_STATE['tokens'].get(candidate, '')
                return HarvestTask(candidate, token, False)
            candidate += timedelta(days=1)
        return None
    try:
        rows = query(
            f"""
            SELECT harvest_date, resumption_token, completed
            FROM {PROGRESS_TABLE}
            WHERE dataset = %s AND harvest_date <= %s AND completed = FALSE
            ORDER BY CASE WHEN resumption_token != '' THEN 0 ELSE 1 END,
                     COALESCE(last_attempt_at, to_timestamp(0)),
                     harvest_date
            LIMIT 1
            """.strip(),
            (ARXIV_DATASET, yesterday),
        )
    except UndefinedTable:
        logger.warning('Progress table %s not found. It will be recreated.', PROGRESS_TABLE)
        ensure_progress_storage()
        rows = []
    if rows:
        row = rows[0]
        return HarvestTask(
            harvest_date=_to_date(row['harvest_date']),
            resumption_token=row.get('resumption_token', '') or '',
            completed=row.get('completed', False),
        )

    existing = query(
        f"SELECT harvest_date FROM {PROGRESS_TABLE} WHERE dataset = %s",
        (ARXIV_DATASET,),
    )
    known_dates = { _to_date(r['harvest_date']) for r in existing }
    candidate = HARVEST_START_DATE
    while candidate <= yesterday:
        if candidate not in known_dates:
            if GlobalConfig.DRYRUN:
                if operations is not None:
                    operations.append({
                        'action': 'seed_task',
                        'harvest_date': candidate.isoformat(),
                    })
                return HarvestTask(candidate, '', False)
            execute(
                f"""
                INSERT INTO {PROGRESS_TABLE} (dataset, harvest_date)
                VALUES (%s, %s)
                ON CONFLICT (dataset, harvest_date) DO NOTHING
                """.strip(),
                (ARXIV_DATASET, candidate),
            )
            return HarvestTask(candidate, '', False)
        candidate += timedelta(days=1)
    return None


def record_attempt(harvest_date: date, operations: Optional[List[dict]] = None) -> None:
    payload = {
        'action': 'record_attempt',
        'harvest_date': harvest_date.isoformat(),
    }
    if GlobalConfig.DRYRUN:
        if operations is not None:
            operations.append(payload)
        return
    execute(
        f"""
        UPDATE {PROGRESS_TABLE}
        SET last_attempt_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE dataset = %s AND harvest_date = %s
        """.strip(),
        (ARXIV_DATASET, harvest_date),
    )


def save_resumption_token(harvest_date: date, token: str, operations: Optional[List[dict]] = None) -> None:
    payload = {
        'action': 'save_resumption_token',
        'harvest_date': harvest_date.isoformat(),
        'resumption_token': token,
    }
    if GlobalConfig.DRYRUN:
        if operations is not None:
            operations.append(payload)
        DRYRUN_STATE['tokens'][harvest_date] = token
        return
    execute(
        f"""
        UPDATE {PROGRESS_TABLE}
        SET resumption_token = %s,
            last_attempt_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE dataset = %s AND harvest_date = %s
        """.strip(),
        (token, ARXIV_DATASET, harvest_date),
    )


def mark_completed(harvest_date: date, operations: Optional[List[dict]] = None) -> None:
    payload = {
        'action': 'mark_completed',
        'harvest_date': harvest_date.isoformat(),
    }
    if GlobalConfig.DRYRUN:
        if operations is not None:
            operations.append(payload)
        DRYRUN_STATE['completed'].add(harvest_date)
        DRYRUN_STATE['tokens'][harvest_date] = ''
        return
    execute(
        f"""
        UPDATE {PROGRESS_TABLE}
        SET resumption_token = '',
            completed = TRUE,
            last_attempt_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE dataset = %s AND harvest_date = %s
        """.strip(),
        (ARXIV_DATASET, harvest_date),
    )


def build_oai_url(task: HarvestTask) -> str:
    if task.resumption_token:
        return (
            f"{OAI_ENDPOINT}?verb=ListRecords"
            f"&resumptionToken={task.resumption_token}"
        )
    day = task.harvest_date.isoformat()
    return (
        f"{OAI_ENDPOINT}?verb=ListRecords"
        f"&from={day}&until={day}&metadataPrefix=arXiv"
    )


def fetch_oai_response(task: HarvestTask) -> str:
    if task.resumption_token:
        params = {
            'verb': 'ListRecords',
            'resumptionToken': task.resumption_token,
        }
    else:
        day = task.harvest_date.isoformat()
        params = {
            'verb': 'ListRecords',
            'from': day,
            'until': day,
            'metadataPrefix': 'arXiv',
        }
    prepared = requests.Request('GET', OAI_ENDPOINT, params=params, headers=HEADERS).prepare()
    logger.info('Fetching OAI records date=%s token=%s url=%s',
                task.harvest_date, task.resumption_token or '', prepared.url)
    if GlobalConfig.DRYRUN or GlobalConfig.DEBUG:
        print(f"[ArXivOAI] GET {prepared.url}")
    response = requests.get(
        OAI_ENDPOINT,
        params=params,
        headers=HEADERS,
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response.text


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
                parts = [part.strip() for part in suffix.split(',') if part.strip()]
                normalized.extend(parts)
                continue
            author = author.replace(':', ' ').strip()
        if author:
            normalized.append(author)
    return [name for name in normalized if name]


def parse_oai_response(xml_text: str) -> tuple[List[ArxivRecord], Optional[str]]:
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
        journal_ref = _clean_text(arxiv_node.find('arxiv:journal-ref', ARXIV_NS))
        doi = _clean_text(arxiv_node.find('arxiv:doi', ARXIV_NS))
        report_no = _clean_text(arxiv_node.find('arxiv:report-no', ARXIV_NS))
        license_url = _clean_text(arxiv_node.find('arxiv:license', ARXIV_NS))
        categories_raw = _clean_text(arxiv_node.find('arxiv:categories', ARXIV_NS))
        categories = [cat.strip() for cat in categories_raw.split() if cat.strip()]
        created_text = _clean_text(arxiv_node.find('arxiv:created', ARXIV_NS))
        updated_text = _clean_text(arxiv_node.find('arxiv:updated', ARXIV_NS))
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
            logger.info('Received resumption token for %s: %s', records[0].paper_id if records else 'n/a', token_text)
            if GlobalConfig.DRYRUN:
                print('[Dryrun] Received resumption token', json.dumps({
                    'token': token_text,
                    'harvest_date': records[0].paper_id if records else None,
                }))
            raise RuntimeError(f"Resumption token encountered: {token_text}")
            return records, token_text
    return records, None


def fetch_existing_ids(ds, paper_ids: Sequence[str]) -> set:
    if not paper_ids:
        return set()
    placeholders = ', '.join(['%s'] * len(paper_ids))
    rows = ds.query(
        f'SELECT paper_id FROM {ds.get_table_name()} WHERE paper_id IN ({placeholders})',
        tuple(paper_ids),
    )
    return {row['paper_id'] for row in rows}


def build_record_payload(oai_record: ArxivRecord) -> dict:
    abstract = oai_record.abstract or ''
    payload = {
        'paper_id': oai_record.paper_id,
        'submitter': [],
        'authors': oai_record.authors,
        'title': oai_record.title,
        'comments': oai_record.comments,
        'journal_ref': oai_record.journal_ref,
        'doi': oai_record.doi,
        'report_no': oai_record.report_no,
        'categories': oai_record.categories,
        'versions': oai_record.versions,
        'hash': build_fingerprint(oai_record),
        'url': f'https://arxiv.org/pdf/{oai_record.paper_id}',
        'license': oai_record.license,
        'abstract': abstract,
        'summary': abstract,
        'categories_flat': oai_record.categories,
    }
    pub_ym = infer_pub_date_year_month(oai_record.paper_id)
    if pub_ym is not None:
        payload['pub_date_year_month'] = pub_ym
    return payload


def persist_records(ds, records: List[ArxivRecord], operations: Optional[List[dict]] = None) -> tuple[int, int]:
    if not records:
        return 0, 0
    paper_ids = [record.paper_id for record in records]
    existing = fetch_existing_ids(ds, paper_ids)
    inserted = 0
    skipped = 0
    for record in records:
        payload = build_record_payload(record)
        if GlobalConfig.DRYRUN:
            print('[Dryrun] Prepared payload', json.dumps(payload, ensure_ascii=False))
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


def process_task(ds, task: HarvestTask, operations: Optional[List[dict]] = None) -> dict:
    stats = {
        'harvest_date': task.harvest_date.isoformat(),
        'fetched': 0,
        'inserted': 0,
        'skipped': 0,
        'iterations': 0,
    }
    current_token = task.resumption_token or ''
    while True:
        record_attempt(task.harvest_date, operations)
        try:
            xml_text = fetch_oai_response(HarvestTask(task.harvest_date, current_token, task.completed))
        except requests.RequestException as exc:
            logger.error('Network error fetching OAI records for %s: %s', task.harvest_date, exc)
            break
        except Exception as exc:  # pragma: no cover - defensive
            logger.error('Unexpected error fetching OAI records for %s: %s', task.harvest_date, exc)
            break

        stats['iterations'] += 1
        records, next_token = parse_oai_response(xml_text)
        stats['fetched'] += len(records)
        if GlobalConfig.DRYRUN and records:
            for record in records:
                print('[Dryrun] Parsed record', json.dumps(record_to_dict(record), ensure_ascii=False))
        inserted, skipped = persist_records(ds, records, operations)
        stats['inserted'] += inserted
        stats['skipped'] += skipped

        if next_token:
            save_resumption_token(task.harvest_date, next_token, operations)
            current_token = next_token
            if not GlobalConfig.DRYRUN:
                time.sleep(1)
            continue

        mark_completed(task.harvest_date, operations)
        break

    return stats


def run(name: Optional[str], page_size: int = 0) -> None:  # page_size kept for CLI signature compatibility
    if name and name != ARXIV_DATASET:
        raise ValueError('ArXiv OAI workflow only supports the "arxiv" dataset.')

    ds = init(ARXIV_DATASET)
    operations: Optional[List[dict]] = [] if GlobalConfig.DRYRUN else None
    if GlobalConfig.DRYRUN:
        DRYRUN_STATE['completed'].clear()
        DRYRUN_STATE['tokens'].clear()

    ensure_progress_storage(operations)

    while True:
        task = load_or_create_task(operations)
        if task is None:
            logger.info('No pending OAI harvest tasks available (up to %s).', _yesterday())
            if GlobalConfig.DRYRUN:
                had_ops = bool(operations)
                _flush_operations(operations)
                if not had_ops:
                    print('Dryrun: no operations to execute.')
                break
            time.sleep(SLEEP_SECONDS)
            continue

        stats = process_task(ds, task, operations)
        logger.info(
            'Harvest complete date=%s fetched=%s inserted=%s skipped=%s iterations=%s',
            stats['harvest_date'],
            stats['fetched'],
            stats['inserted'],
            stats['skipped'],
            stats['iterations'],
        )

        if GlobalConfig.DRYRUN:
            had_ops = bool(operations)
            _flush_operations(operations)
            if not had_ops:
                print('Dryrun: cycle completed (no operations recorded).')
            time.sleep(SLEEP_SECONDS)
            continue

        time.sleep(SLEEP_SECONDS)


__all__ = [
    'run',
]
