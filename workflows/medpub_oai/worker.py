import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

import requests

from lib.config import GlobalConfig
from lib.dataset import init
from lib.psql import execute, query
from lib.utilitas import HEADERS
from psycopg.errors import UndefinedTable

logger = logging.getLogger(__name__)

MEDPUB_DATASET = 'medpub'
PROGRESS_TABLE = 'ts_medpub_oai_progress'
OAI_ENDPOINT = 'https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh/'
METADATA_PREFIX = 'pmc_fm'
HARVEST_START_DATE = date(2025, 1, 1)
REQUEST_TIMEOUT = (10, 60)
SLEEP_SECONDS = 10

DRYRUN_STATE = {
    'completed': set(),
    'tokens': {},
}

OAI_NS = {'oai': 'http://www.openarchives.org/OAI/2.0/'}
XML_NS = 'http://www.w3.org/XML/1998/namespace'


@dataclass
class HarvestTask:
    harvest_date: date
    resumption_token: str
    completed: bool


@dataclass
class MedpubRecord:
    id: int
    title: str
    abstract: str
    journal: str
    authors: List[str]
    isbn: str
    pub_date: str
    pub_date_year: Optional[int]
    language: str
    country: str
    publication_types: List[str]
    mesh_headings: List[dict]
    chemicals: List[dict]
    article_ids: List[dict]
    article_ids_flat: Dict[str, str]


def _flush_operations(operations: Optional[List[dict]]) -> None:
    if operations:
        print('Dryrun operations:')
        print(json.dumps(operations, ensure_ascii=False, indent=2))
        operations.clear()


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
            parts.append(_extract_text(aff))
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
        surname = _extract_text(name_node.find('j:surname', ns)) if name_node is not None else ''
        given = _extract_text(name_node.find('j:given-names', ns)) if name_node is not None else ''
        suffix = _extract_text(name_node.find('j:suffix', ns)) if name_node is not None else ''
        name_parts = [part for part in (given, surname) if part]
        name = ' '.join(name_parts)
        if suffix:
            name = f"{name}, {suffix}" if name else suffix
        if not name:
            name = _extract_text(contrib.find('j:string-name', ns))
        if not name:
            continue
        aff_ids = [xref.get('rid') for xref in contrib.findall('j:xref[@ref-type="aff"]', ns) if xref.get('rid')]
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
        'pmid': 'pubmed',
        'pubmed': 'pubmed',
        'pmcid': 'pmcid',
        'pmc': 'pmcid',
        'pmcid-ver': 'pmcid_ver',
        'doi': 'doi',
        'issn': 'issn',
        'isbn': 'isbn',
        'pmcaid': 'pmcaid',
        'pmcaiid': 'pmcaiid',
        'manuscript-id': 'manuscript_id',
        'manuscript-id-alternative': 'manuscript_id_alternative',
    }
    lowered = raw_type.lower() if raw_type else ''
    return mapping.get(lowered, lowered)


def _collect_article_ids(article_meta: ET.Element, ns: Dict[str, str]) -> Tuple[List[dict], Dict[str, str]]:
    ids: List[dict] = []
    flat: Dict[str, str] = {}
    for node in article_meta.findall('j:article-id', ns):
        raw_type = (node.get('pub-id-type') or '').strip()
        value = (node.text or '').strip()
        if not value:
            continue
        norm_type = _normalize_id_type(raw_type)
        id_type = norm_type or raw_type or 'unknown'
        entry = {
            'IdType': id_type,
            'Value': value,
        }
        ids.append(entry)
        key = (norm_type or raw_type).lower() if (norm_type or raw_type) else ''
        if key and key not in flat:
            flat[key] = value
    return ids, flat


def _numeric_identifier(value: str) -> Optional[int]:
    if not value:
        return None
    digits = ''.join(ch for ch in value if ch.isdigit())
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


def _determine_record_id(flat_ids: Dict[str, str]) -> Optional[int]:
    priority = ['pubmed', 'pmcaid', 'pmcaiid', 'pmcid', 'pmcid_ver']
    for key in priority:
        candidate = _numeric_identifier(flat_ids.get(key))
        if candidate is not None:
            return candidate
    for value in flat_ids.values():
        candidate = _numeric_identifier(value)
        if candidate is not None:
            return candidate
    return None


def _collect_publication_types(article: ET.Element, article_meta: ET.Element, ns: Dict[str, str]) -> List[str]:
    types = set()
    article_type = article.get('article-type')
    if article_type:
        types.add(article_type)
    for subject in article_meta.findall('j:article-categories/j:subj-group/j:subject', ns):
        text = _extract_text(subject)
        if text:
            types.add(text)
    return sorted(types)


def _extract_pub_date_year(pub_date: str) -> Optional[int]:
    if not pub_date:
        return None
    match = re.match(r'(\\d{4})', pub_date)
    if match:
        try:
            return int(match.group(1))
        except ValueError:
            return None
    return None


def _parse_medpub_article(article: ET.Element) -> Optional[MedpubRecord]:
    ns = _collect_namespace(article)
    front = article.find('j:front', ns)
    if front is None:
        front = article.find('front')
    if front is None:
        return None
    article_meta = front.find('j:article-meta', ns)
    if article_meta is None:
        article_meta = front.find('article-meta')
    if article_meta is None:
        return None
    title_node = article_meta.find('j:title-group/j:article-title', ns)
    if title_node is None:
        title_node = article_meta.find('title-group/article-title')
    title = _extract_text(title_node)
    if not title:
        return None
    journal_node = front.find('j:journal-meta/j:journal-title-group/j:journal-title', ns)
    if journal_node is None:
        journal_node = front.find('journal-meta/journal-title-group/journal-title')
    journal = _extract_text(journal_node)
    abstract = _extract_abstract(article_meta, ns)
    isbn = _extract_issn(front, ns)
    language = article.get(f'{{{XML_NS}}}lang', '') or ''
    affiliations = _collect_affiliations(article_meta, ns)
    authors = _collect_authors(article_meta, ns, affiliations)
    country = _extract_country(article_meta, ns)
    publication_types = _collect_publication_types(article, article_meta, ns)
    article_ids, article_ids_flat = _collect_article_ids(article_meta, ns)
    record_id = _determine_record_id(article_ids_flat)
    if record_id is None:
        return None
    pub_date = _extract_pub_date(article_meta, ns)
    pub_date_year = _extract_pub_date_year(pub_date)
    mesh_headings: List[dict] = []
    chemicals: List[dict] = []
    return MedpubRecord(
        id=record_id,
        title=title,
        abstract=abstract or '',
        journal=journal or '',
        authors=authors,
        isbn=isbn or '',
        pub_date=pub_date or '',
        pub_date_year=pub_date_year,
        language=language,
        country=country or '',
        publication_types=publication_types,
        mesh_headings=mesh_headings,
        chemicals=chemicals,
        article_ids=article_ids,
        article_ids_flat=article_ids_flat,
    )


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
            (MEDPUB_DATASET, yesterday),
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
        (MEDPUB_DATASET,),
    )
    known_dates = {_to_date(r['harvest_date']) for r in existing}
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
                (MEDPUB_DATASET, candidate),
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
        (MEDPUB_DATASET, harvest_date),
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
        (token, MEDPUB_DATASET, harvest_date),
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
        (MEDPUB_DATASET, harvest_date),
    )


def build_oai_request(task: HarvestTask) -> Dict[str, str]:
    if task.resumption_token:
        return {
            'verb': 'ListRecords',
            'resumptionToken': task.resumption_token,
        }
    day = task.harvest_date.isoformat()
    return {
        'verb': 'ListRecords',
        'from': day,
        'until': day,
        'metadataPrefix': METADATA_PREFIX,
    }


def fetch_oai_response(task: HarvestTask) -> str:
    params = build_oai_request(task)
    prepared = requests.Request('GET', OAI_ENDPOINT, params=params, headers=HEADERS).prepare()
    logger.info('Fetching PMC OAI records date=%s token=%s url=%s',
                task.harvest_date, task.resumption_token or '', prepared.url)
    if GlobalConfig.DRYRUN or GlobalConfig.DEBUG:
        print(f"[MedPubOAI] GET {prepared.url}")
    response = requests.get(
        OAI_ENDPOINT,
        params=params,
        headers=HEADERS,
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response.text


def parse_oai_response(xml_text: str) -> Tuple[List[MedpubRecord], Optional[str]]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise RuntimeError(f'Unable to parse OAI response: {exc}')

    error = root.find('oai:error', OAI_NS)
    if error is not None:
        code = error.get('code', 'unknown')
        message = (error.text or '').strip()
        if code == 'noRecordsMatch':
            return [], None
        raise RuntimeError(f'OAI error {code}: {message}')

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
        article_node: Optional[ET.Element] = None
        for child in metadata:
            if child.tag.endswith('article'):
                article_node = child
                break
        if article_node is None:
            continue
        medpub_record = _parse_medpub_article(article_node)
        if medpub_record is None:
            continue
        records.append(medpub_record)

    resumption_node = list_records.find('oai:resumptionToken', OAI_NS)
    if resumption_node is not None:
        token_text = (resumption_node.text or '').strip()
        if token_text:
            return records, token_text
    return records, None


def fetch_existing_ids(ds, record_ids: Sequence[int]) -> set:
    if not record_ids:
        return set()
    placeholders = ', '.join(['%s'] * len(record_ids))
    rows = ds.query(
        f'SELECT id FROM {ds.get_table_name()} WHERE id IN ({placeholders})',
        tuple(record_ids),
    )
    return {row['id'] for row in rows}


def build_record_payload(record: MedpubRecord) -> dict:
    payload = {
        'id': record.id,
        'title': record.title,
        'abstract': record.abstract,
        'journal': record.journal,
        'authors': record.authors,
        'isbn': record.isbn,
        'pub_date': record.pub_date,
        'pub_date_year': record.pub_date_year,
        'language': record.language,
        'country': record.country,
        'publication_types': record.publication_types,
        'mesh_headings': record.mesh_headings,
        'chemicals': record.chemicals,
        'article_ids': record.article_ids,
    }
    if record.article_ids_flat:
        payload['article_ids_flat'] = record.article_ids_flat
    return payload


def persist_records(ds, records: List[MedpubRecord], operations: Optional[List[dict]] = None) -> Tuple[int, int]:
    if not records:
        return 0, 0
    record_ids = [record.id for record in records]
    existing = fetch_existing_ids(ds, record_ids)
    inserted = 0
    skipped = 0
    for record in records:
        payload = build_record_payload(record)
        if GlobalConfig.DRYRUN:
            print('[Dryrun] Prepared payload', json.dumps(payload, ensure_ascii=False))
        if record.id in existing:
            skipped += 1
            if operations is not None:
                operations.append({
                    'action': 'skip_existing',
                    'id': record.id,
                })
            continue
        if operations is not None and GlobalConfig.DRYRUN:
            operations.append({
                'action': 'insert_ts_medpub',
                'payload': payload,
            })
        else:
            ds.insert(payload, deplicate_ignore=['id'])
        inserted += 1
        existing.add(record.id)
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
        except Exception as exc:  # pragma: no cover
            logger.error('Unexpected error fetching OAI records for %s: %s', task.harvest_date, exc)
            break

        stats['iterations'] += 1
        records, next_token = parse_oai_response(xml_text)
        stats['fetched'] += len(records)
        if GlobalConfig.DRYRUN and records:
            for record in records:
                print('[Dryrun] Parsed record', json.dumps(record.__dict__, ensure_ascii=False))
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


def run(name: Optional[str], page_size: int = 0) -> None:
    if name and name != MEDPUB_DATASET:
        raise ValueError('MedPub OAI workflow only supports the "medpub" dataset.')

    ds = init(MEDPUB_DATASET)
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
            'MedPub harvest complete date=%s fetched=%s inserted=%s skipped=%s iterations=%s',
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
