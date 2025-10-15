import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from html import unescape
from typing import List, Optional, Sequence
from urllib.parse import quote, urlencode
from xml.etree import ElementTree as ET

import requests

from lib.config import GlobalConfig
from lib.dataset import init
from lib.psql import execute, query
from lib.utilitas import HEADERS, sha256

logger = logging.getLogger(__name__)


ARXIV_DATASET = 'arxiv'
PROGRESS_TABLE = 'ts_arxiv_atom_progress'
ARXIV_FEED_URL = 'https://export.arxiv.org/api/query'
CATEGORY_TERMS = [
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

ARXIV_SEARCH_QUERY = '(' + ' OR '.join(f'cat:{term}' for term in CATEGORY_TERMS) + ')'
DEFAULT_PAGE_SIZE = 100
SLEEP_SECONDS = 10
REQUEST_TIMEOUT = (5, 30)

ATOM_NS = {
    'atom': 'http://www.w3.org/2005/Atom',
    'arxiv': 'http://arxiv.org/schemas/atom',
    'dc': 'http://purl.org/dc/elements/1.1/',
}


@dataclass
class ArxivEntry:
    paper_id: str
    version: Optional[str]
    title: str
    summary: str
    abstract: str
    published: Optional[datetime]
    updated: Optional[datetime]
    authors: List[str]
    submitter: str
    comments: str
    journal_ref: str
    doi: str
    report_no: str
    categories: List[str]
    license: str
    versions: List[dict]


def ensure_progress_storage(page_size: int, operations: Optional[List[dict]] = None) -> None:
    ddl_sql = f"""
    CREATE TABLE IF NOT EXISTS {PROGRESS_TABLE} (
        dataset VARCHAR PRIMARY KEY,
        start_offset BIGINT NOT NULL DEFAULT 0,
        page_size INTEGER NOT NULL DEFAULT {DEFAULT_PAGE_SIZE},
        last_paper_id VARCHAR NOT NULL DEFAULT '',
        last_published TIMESTAMP WITHOUT TIME ZONE NULL,
        updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """.strip()
    insert_sql = f"""
    INSERT INTO {PROGRESS_TABLE} (dataset, start_offset, page_size)
    VALUES (%s, %s, %s)
    ON CONFLICT (dataset) DO NOTHING
    """.strip()
    if GlobalConfig.DRYRUN:
        if operations is not None:
            operations.append({
                'action': 'ensure_progress_table',
                'sql': ddl_sql,
            })
            operations.append({
                'action': 'ensure_progress_seed',
                'dataset': ARXIV_DATASET,
                'start_offset': 0,
                'page_size': page_size,
            })
        return
    execute(ddl_sql)
    execute(insert_sql, (ARXIV_DATASET, 0, page_size))


def load_progress() -> tuple[int, int, Optional[str], Optional[datetime]]:
    try:
        rows = query(
            f"SELECT start_offset, page_size, last_paper_id, last_published FROM {PROGRESS_TABLE} WHERE dataset = %s",
            (ARXIV_DATASET,),
        )
    except Exception as exc:
        logger.warning('Unable to load progress state: %s', exc)
        return 0, DEFAULT_PAGE_SIZE, None, None
    if not rows:
        return 0, DEFAULT_PAGE_SIZE, None, None
    row = rows[0]
    start_offset = row.get('start_offset', 0) or 0
    page_size = row.get('page_size', DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE
    last_paper_id = row.get('last_paper_id')
    last_published = row.get('last_published')
    return start_offset, page_size, last_paper_id, last_published


def update_progress(
    start_offset: int,
    page_size: int,
    last_paper_id: Optional[str],
    last_published: Optional[datetime],
    operations: Optional[List[dict]] = None,
) -> None:
    if GlobalConfig.DRYRUN:
        if operations is not None:
            operations.append({
                'action': 'update_progress',
                'dataset': ARXIV_DATASET,
                'start_offset': start_offset,
                'page_size': page_size,
                'last_paper_id': last_paper_id,
                'last_published': last_published.isoformat() if last_published else None,
            })
        return
    execute(
        f"""
        INSERT INTO {PROGRESS_TABLE} (dataset, start_offset, page_size, last_paper_id, last_published, updated_at)
        VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
        ON CONFLICT (dataset) DO UPDATE SET
            start_offset = EXCLUDED.start_offset,
            page_size = EXCLUDED.page_size,
            last_paper_id = EXCLUDED.last_paper_id,
            last_published = EXCLUDED.last_published,
            updated_at = CURRENT_TIMESTAMP
        """.strip(),
        (ARXIV_DATASET, start_offset, page_size,
         last_paper_id or '', last_published),
    )


def fetch_feed(start: int, page_size: int) -> str:
    non_search_params = {
        'sortBy': 'submittedDate',
        'sortOrder': 'ascending',
        'max_results': page_size,
        'start': start,
    }
    encoded_search_query = quote(ARXIV_SEARCH_QUERY, safe=':+()')
    query_string = urlencode(non_search_params, doseq=True)
    request_url = f"{ARXIV_FEED_URL}?search_query={encoded_search_query}&{query_string}"
    logger.info('Fetching ArXiv feed url=%s params=%s', request_url, non_search_params)
    if GlobalConfig.DRYRUN or GlobalConfig.DEBUG:
        print(f"[ArXivAtom] GET {request_url}")
    response = requests.get(
        request_url,
        headers=HEADERS,
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response.text


def parse_datetime(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    value = value.strip()
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def clean_text(value: Optional[str]) -> str:
    if value is None:
        return ''
    return unescape(value).strip()


def split_version(raw_id: str) -> tuple[str, Optional[str]]:
    if 'v' not in raw_id:
        return raw_id, None
    base, version = raw_id.rsplit('v', 1)
    if version.isdigit():
        return base, f'v{version}'
    return raw_id, None


def extract_abstract(summary: str) -> str:
    summary = clean_text(summary)
    marker = 'Abstract:'
    if marker in summary:
        return summary.split(marker, 1)[1].strip()
    return summary


def parse_entry(entry: ET.Element) -> ArxivEntry:
    raw_id = clean_text(entry.findtext(
        'atom:id', default='', namespaces=ATOM_NS))
    id_part = raw_id.rsplit('/', 1)[-1] if raw_id else ''
    paper_id, version = split_version(id_part)
    title = clean_text(entry.findtext(
        'atom:title', default='', namespaces=ATOM_NS))
    summary = clean_text(entry.findtext(
        'atom:summary', default='', namespaces=ATOM_NS))
    abstract = extract_abstract(summary)
    published = parse_datetime(entry.findtext(
        'atom:published', namespaces=ATOM_NS))
    updated = parse_datetime(entry.findtext(
        'atom:updated', namespaces=ATOM_NS))
    authors = [
        clean_text(author.findtext(
            'atom:name', default='', namespaces=ATOM_NS))
        for author in entry.findall('atom:author', namespaces=ATOM_NS)
    ]
    authors = [author for author in authors if author]
    submitter = clean_text(entry.findtext(
        'arxiv:submitter', namespaces=ATOM_NS))
    comments = clean_text(entry.findtext('arxiv:comment', namespaces=ATOM_NS))
    journal_ref = clean_text(entry.findtext(
        'arxiv:journal_ref', namespaces=ATOM_NS))
    doi = clean_text(entry.findtext('arxiv:doi', namespaces=ATOM_NS))
    report_no = clean_text(entry.findtext(
        'arxiv:report-no', namespaces=ATOM_NS))
    categories = sorted({
        clean_text(cat.get('term', ''))
        for cat in entry.findall('atom:category', namespaces=ATOM_NS)
        if clean_text(cat.get('term', ''))
    })
    license_link = next(
        (
            clean_text(link.get('href', ''))
            for link in entry.findall('atom:link', namespaces=ATOM_NS)
            if link.get('rel') == 'license'
        ),
        '',
    )
    versions = []
    for version_node in entry.findall('arxiv:version', namespaces=ATOM_NS):
        name = version_node.get('name')
        created = clean_text(version_node.text)
        if name:
            versions.append({'version': name, 'created': created})
    if not versions and version:
        versions.append({'version': version})
    return ArxivEntry(
        paper_id=paper_id,
        version=version,
        title=title,
        summary=summary,
        abstract=abstract,
        published=published,
        updated=updated,
        authors=authors,
        submitter=submitter,
        comments=comments,
        journal_ref=journal_ref,
        doi=doi,
        report_no=report_no,
        categories=categories,
        license=license_link,
        versions=versions,
    )


def parse_feed(feed_xml: str) -> List[ArxivEntry]:
    try:
        root = ET.fromstring(feed_xml)
    except ET.ParseError as exc:
        logger.error('Failed to parse ArXiv feed: %s', exc)
        return []
    entries = []
    for entry_node in root.findall('atom:entry', namespaces=ATOM_NS):
        try:
            entries.append(parse_entry(entry_node))
        except Exception as exc:  # pragma: no cover - defensive parsing guard
            logger.error('Failed to parse entry: %s', exc)
    return entries


def build_record(entry: ArxivEntry) -> dict:
    abstract = entry.abstract or entry.summary or ''
    hash_source = abstract or entry.title or entry.paper_id
    record = {
        'paper_id': entry.paper_id,
        'submitter': [entry.submitter] if entry.submitter else [],
        'authors': entry.authors,
        'title': entry.title,
        'comments': entry.comments,
        'journal_ref': entry.journal_ref,
        'doi': entry.doi,
        'report_no': entry.report_no,
        'categories': entry.categories,
        'versions': entry.versions,
        'hash': sha256(hash_source),
        'url': f'https://arxiv.org/pdf/{entry.paper_id}',
        'license': entry.license,
        'abstract': abstract,
        'summary': abstract,
        'categories_flat': entry.categories,
    }
    if entry.published:
        record['pub_date_year_month'] = entry.published.year * \
            100 + entry.published.month
    return record


def fetch_existing_ids(ds, paper_ids: Sequence[str]) -> set[str]:
    if not paper_ids:
        return set()
    placeholders = ', '.join(['%s'] * len(paper_ids))
    rows = ds.query(
        f'SELECT paper_id FROM {ds.get_table_name()} WHERE paper_id IN ({placeholders})',
        tuple(paper_ids),
    )
    return {row['paper_id'] for row in rows}


def persist_entries(ds, entries: List[ArxivEntry], operations: Optional[List[dict]] = None) -> tuple[int, int, Optional[ArxivEntry]]:
    if not entries:
        return 0, 0, None
    paper_ids = [entry.paper_id for entry in entries]
    existing = fetch_existing_ids(ds, paper_ids)
    inserted = 0
    skipped = 0
    for entry in entries:
        if entry.paper_id in existing:
            skipped += 1
            if operations is not None:
                operations.append({
                    'action': 'skip_existing',
                    'paper_id': entry.paper_id,
                })
            continue
        record = build_record(entry)
        if GlobalConfig.DRYRUN:
            if operations is not None:
                operations.append({
                    'action': 'insert_ts_arxiv',
                    'paper_id': record['paper_id'],
                    'title': record['title'],
                })
        else:
            ds.insert(record, deplicate_ignore=['paper_id'])
        inserted += 1
    return inserted, skipped, entries[-1]


def process_cycle(
    ds,
    start_offset: int,
    page_size: int,
    operations: Optional[List[dict]] = None,
) -> dict:
    stats = {
        'fetched': 0,
        'inserted': 0,
        'skipped': 0,
        'start_offset': start_offset,
    }
    current_start = start_offset
    while True:
        try:
            feed_xml = fetch_feed(current_start, page_size)
        except requests.RequestException as exc:
            logger.error(
                'Failed to fetch ArXiv feed (start=%s): %s', current_start, exc)
            break
        entries = parse_feed(feed_xml)
        if not entries:
            logger.info(
                'No entries returned for start=%s; stopping cycle.', current_start)
            break
        stats['fetched'] += len(entries)
        inserted, skipped, last_entry = persist_entries(
            ds, entries, operations)
        stats['inserted'] += inserted
        stats['skipped'] += skipped
        if len(entries) == page_size:
            next_start = current_start + page_size
            last_paper_id = last_entry.paper_id if last_entry else None
            last_published = last_entry.published if last_entry else None
            update_progress(next_start, page_size, last_paper_id,
                            last_published, operations)
            current_start = next_start
            logger.info(
                'Processed full page start=%s inserted=%s skipped=%s; advancing to %s',
                current_start - page_size,
                inserted,
                skipped,
                current_start,
            )
            continue
        logger.info(
            'Processed partial page start=%s inserted=%s skipped=%s; holding progress.',
            current_start,
            inserted,
            skipped,
        )
        break
    return stats


def run(name: Optional[str], page_size: int = DEFAULT_PAGE_SIZE) -> None:
    if name and name != ARXIV_DATASET:
        raise ValueError(
            'ArXiv atom workflow only supports the "arxiv" dataset.')
    ds = init(ARXIV_DATASET)
    operations: Optional[List[dict]] = [] if GlobalConfig.DRYRUN else None
    ensure_progress_storage(page_size, operations)
    while True:
        start_offset, persisted_page_size, _, _ = load_progress()
        effective_page_size = persisted_page_size or page_size or DEFAULT_PAGE_SIZE
        stats = process_cycle(
            ds, start_offset, effective_page_size, operations)
        logger.info(
            'Cycle complete start=%s fetched=%s inserted=%s skipped=%s',
            stats['start_offset'],
            stats['fetched'],
            stats['inserted'],
            stats['skipped'],
        )
        if GlobalConfig.DRYRUN:
            if operations:
                print('Dryrun operations:')
                print(json.dumps(operations, ensure_ascii=False, indent=2))
            else:
                print('Dryrun: no operations to execute.')
            break
        time.sleep(SLEEP_SECONDS)


__all__ = [
    'run',
]
