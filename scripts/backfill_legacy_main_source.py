#!/usr/bin/env python3
"""Backfill current commons tables from the pre-refactor main database.

The legacy database is treated as another metadata source.  Rows are
normalized into the current schema and then merged with non-empty value
protection, matching the OAI ingestion contract instead of replacing current
records wholesale.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from hashlib import md5
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional, Sequence

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.arxiv import normalize_categories, normalize_version  # noqa: E402
from lib.env import load_root_env  # noqa: E402


LOGGER = logging.getLogger('legacy_source_backfill')

TARGET_SCHEMA = 'commons'
ARXIV_TABLE = f'{TARGET_SCHEMA}.data_arxiv'
ARXIV_ORG_TABLE = f'{TARGET_SCHEMA}.data_arxiv_organizations'
PUBMED_TABLE = f'{TARGET_SCHEMA}.data_pubmed'
PUBMED_JOURNAL_TABLE = f'{TARGET_SCHEMA}.data_pubmed_journals'
PUBMED_CITATION_TABLE = f'{TARGET_SCHEMA}.data_pubmed_citation'

DEFAULT_LEGACY_HOST = '34.74.104.129'
DEFAULT_LEGACY_DB = 'ii_dev'
DEFAULT_STATE_FILE = ROOT / 'tmp' / 'legacy_main_backfill_state.json'

SOURCE_ORDER = (
    'arxiv-orgs',
    'pubmed-journals',
    'arxiv',
    'arxiv-vectors',
    'pubmed-articles',
    'pubmed-vectors',
    'pubmed-citations',
)

EXTRA_SOURCES = {
    'arxiv-missing',
    'pubmed-missing',
    'pubmed-tail',
    'pubmed-needed',
}


@dataclass
class SourceStats:
    source: str
    read: int = 0
    normalized: int = 0
    skipped: int = 0
    upserted: int = 0
    vector_updated: int = 0
    fallback_publish_date: int = 0
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            'source': self.source,
            'read': self.read,
            'normalized': self.normalized,
            'skipped': self.skipped,
            'upserted': self.upserted,
            'vector_updated': self.vector_updated,
            'fallback_publish_date': self.fallback_publish_date,
            'warnings': self.warnings,
        }


def _clean_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_text_or_empty(value: Any) -> str:
    return _clean_text(value) or ''


def normalize_pmcid(value: Any) -> Optional[int]:
    text = _clean_text(value)
    if not text:
        return None
    text = text.split('.', 1)[0]
    if text.lower().startswith('pmc'):
        text = text[3:]
    digits = ''.join(re.findall(r'\d+', text))
    return int(digits) if digits else None


def normalize_pmid(value: Any) -> Optional[int]:
    """Normalize PMID by keeping all digits from the source value."""

    text = _clean_text(value)
    if not text:
        return None
    digits = ''.join(re.findall(r'\d+', text))
    return int(digits) if digits else None


def normalize_doi(value: Any) -> Optional[str]:
    text = _clean_text(value)
    if not text:
        return None
    lowered = text.lower()
    if lowered.startswith('doi:'):
        lowered = lowered[4:].strip()
    for marker in ('pmid:', 'pmcid:', ';pmid', ';pmcid'):
        index = lowered.find(marker)
        if index >= 0:
            lowered = lowered[:index]
    lowered = lowered.strip().strip(' .;,')
    match = re.search(r'10\.\d{4,9}/\S+', lowered)
    if match:
        lowered = match.group(0).strip().strip(' .;,')
    return lowered or None


def _text_array(value: Any) -> list[str]:
    if value is None:
        return []
    values: Iterable[Any]
    if isinstance(value, list):
        values = value
    elif isinstance(value, tuple):
        values = value
    else:
        values = [value]
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = _clean_text(item)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _split_text_array(value: Any) -> list[str]:
    result: list[str] = []
    for item in _text_array(value):
        result.extend(part for part in item.split() if part)
    return _dedupe(result)


def _dedupe(values: Sequence[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _clean_text(value)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _json_object(value: Any) -> Optional[dict[str, Any]]:
    if not isinstance(value, dict):
        return None
    return value or None


def _json_array(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _journal_title_hash_key(title: Any) -> Optional[str]:
    text = _clean_text(title)
    if not text:
        return None
    return md5(text.upper().encode('utf-8')).hexdigest()


def _publish_date_from_yyyymmdd(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if 17000100 <= number <= 21001231:
        return number
    return None


def _publish_date_from_year_month(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    year = number // 100
    month = number % 100
    if 1700 <= year <= 2100 and 0 <= month <= 12:
        return year * 10000 + month * 100
    return None


def _publish_date_from_year(value: Any) -> Optional[int]:
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    if 1700 <= year <= 2100:
        return year * 10000
    return None


def infer_arxiv_publish_date(paper_id: Any, year_month: Any) -> Optional[int]:
    by_month = _publish_date_from_year_month(year_month)
    if by_month and by_month >= 19000000:
        return by_month

    text = _clean_text(paper_id)
    if not text:
        return None
    match = re.match(r'^(\d{2})(\d{2})\.\d+', text)
    if not match and '/' in text:
        match = re.match(r'^(\d{2})(\d{2})\d+', text.rsplit('/', 1)[-1])
    if not match:
        return None
    year_suffix = int(match.group(1))
    month = int(match.group(2))
    year = 1900 + year_suffix if year_suffix >= 91 else 2000 + year_suffix
    if 1900 <= year <= 2100 and 1 <= month <= 12:
        return year * 10000 + month * 100
    return None


def _parse_date_text(value: Any) -> Optional[int]:
    text = _clean_text(value)
    if not text:
        return None
    parts = re.findall(r'\d+', text)
    if not parts or len(parts[0]) < 4:
        return None
    year = int(parts[0][:4])
    month = int(parts[1]) if len(parts) > 1 else 0
    day = int(parts[2]) if len(parts) > 2 else 0
    if not (1700 <= year <= 2100 and 0 <= month <= 12):
        return None
    if month == 0:
        day = 0
    elif day < 0 or day > 31:
        day = 0
    candidate = year * 10000 + month * 100 + day
    if 17000100 <= candidate <= 21001231:
        return candidate
    if year > 1700:
        return candidate
    return None


PUBMED_DATE_PRIORITY = (
    'epub',
    'ppub',
    'pub',
    'epub-ppub',
    'collection',
    'pmc-release',
    'online',
    'preprint',
    'epreprint',
    'accepted',
    'corrected-typeset',
    'received',
)


def infer_pubmed_publish_date(row: dict[str, Any]) -> tuple[int, bool]:
    direct = _publish_date_from_yyyymmdd(row.get('pub_date_yyyymmdd'))
    if direct:
        return direct, False
    by_month = _publish_date_from_year_month(row.get('pub_date_year_month'))
    if by_month:
        return by_month, False
    by_year = _publish_date_from_year(row.get('pub_date_year'))
    if by_year:
        return by_year, False

    dates = _json_object(row.get('dates_json')) or {}
    candidates: list[tuple[int, int, int]] = []
    priority_map = {name: index for index, name in enumerate(PUBMED_DATE_PRIORITY)}
    for source, value in dates.items():
        parsed = _parse_date_text(value)
        if not parsed:
            continue
        month = (parsed // 100) % 100
        day = parsed % 100
        precision = 2 if day else (1 if month else 0)
        priority = priority_map.get(str(source), len(priority_map))
        candidates.append((priority, -precision, parsed))
    if candidates:
        candidates.sort()
        return candidates[0][2], False
    return 17000100, True


def _flatten_subject_values(value: Any) -> list[str]:
    values: list[str] = []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        for item in value:
            values.extend(_flatten_subject_values(item))
        return values
    if isinstance(value, dict):
        descriptor = value.get('DescriptorName')
        if descriptor:
            values.append(descriptor)
        qualifiers = value.get('Qualifiers')
        if qualifiers:
            values.extend(_flatten_subject_values(qualifiers))
        name = value.get('Name')
        if name:
            values.append(name)
        if descriptor or qualifiers or name:
            return values
        for item in value.values():
            values.extend(_flatten_subject_values(item))
    return values


def normalize_subjects(
    subjects_json: Any,
    keywords: Any,
) -> tuple[Optional[dict[str, Any]], list[str]]:
    subjects = dict(subjects_json) if isinstance(subjects_json, dict) else {}
    keyword_values = _text_array(keywords)
    if keyword_values:
        existing_keywords = _text_array(subjects.get('keywords'))
        subjects['keywords'] = _dedupe([*existing_keywords, *keyword_values])
    flat_values = _flatten_subject_values(subjects)
    return (subjects or None), _dedupe(flat_values)


def normalize_arxiv_row(row: dict[str, Any]) -> Optional[dict[str, Any]]:
    paper_id = _clean_text(row.get('paper_id'))
    if not paper_id:
        return None
    categories = normalize_categories(
        _split_text_array(row.get('categories_flat'))
        or _split_text_array(row.get('categories'))
    )
    if not categories:
        return None
    publish_date = infer_arxiv_publish_date(
        paper_id,
        row.get('pub_date_year_month'),
    )
    if publish_date is None:
        return None
    submitter_values = _text_array(row.get('submitter'))
    submitter = submitter_values[0] if submitter_values else ''
    return {
        'id': paper_id,
        'submitter': submitter,
        'authors': _text_array(row.get('authors')),
        'title': _clean_text_or_empty(row.get('title')),
        'comments': _clean_text_or_empty(row.get('comments')),
        'journal_ref': _clean_text_or_empty(row.get('journal_ref')),
        'doi': normalize_doi(row.get('doi')) or '',
        'report_no': _clean_text_or_empty(row.get('report_no')),
        'categories': categories,
        'version': normalize_version(row.get('versions')),
        'license': _clean_text_or_empty(row.get('license')),
        'abstract': _clean_text_or_empty(row.get('abstract')),
        'citation_count': row.get('citation_count'),
        'ads_bibcode': _clean_text(row.get('ads_bibcode')),
        'publish_date': publish_date,
        'orgs_ror': _text_array(row.get('orgs_ror')),
        'orgs_nk': _text_array(row.get('orgs_nk')),
        'organizations': _clean_text_or_empty(row.get('organizations')),
        'introduction': _clean_text_or_empty(row.get('introduction')),
        'vector': _clean_text(row.get('vector')),
    }


def _format_author(row: dict[str, Any]) -> Optional[str]:
    surname = _clean_text(row.get('surname_raw'))
    given = _clean_text(row.get('given_raw'))
    name = ' '.join(part for part in (given, surname) if part)
    return name or None


def normalize_pubmed_row(row: dict[str, Any]) -> Optional[dict[str, Any]]:
    pmcid = normalize_pmcid(row.get('pmcid'))
    if pmcid is None:
        return None
    subjects, subject_values = normalize_subjects(
        row.get('subjects_json'),
        row.get('keywords'),
    )
    categories = _dedupe([
        *_text_array(row.get('categories_flat')),
        *subject_values,
    ])
    publish_date, fallback = infer_pubmed_publish_date(row)
    return {
        'article_uuid': _clean_text(row.get('article_uuid')),
        'pmcid': pmcid,
        'pmid': normalize_pmid(row.get('pmid')),
        'doi': normalize_doi(row.get('doi')),
        'publisher_id_raw': _clean_text(row.get('publisher_id_raw')),
        'article_type_raw': _clean_text(row.get('article_type_raw')),
        'title': _clean_text_or_empty(row.get('title')),
        'checksum_sha256': _clean_text(row.get('checksum_sha256')),
        'dates_json': _json_object(row.get('dates_json')),
        'subjects': subjects,
        'copyright_statement': _clean_text(
            row.get('copyright_statement')
        ),
        'copyright_year': _clean_text(row.get('copyright_year')),
        'license_text': _clean_text(row.get('license_text')),
        'license_href': _clean_text(row.get('license_href')),
        'license_type': _clean_text(row.get('license_type')),
        'holder': _clean_text(row.get('holder')),
        'permissions_extras': _json_object(row.get('permissions_extras')),
        'stored_files_json': row.get('stored_files_json'),
        'processing_status': _clean_text(row.get('processing_status')),
        'funding_statements': _text_array(row.get('funding_statements')),
        'funders_json': row.get('funders_json'),
        'self_uris_json': row.get('self_uris_json'),
        'supplementary_json': row.get('supplementary_json'),
        'isbn': _clean_text(row.get('isbn')),
        'abstract': (
            _clean_text(row.get('abstract_text'))
            or _clean_text(row.get('abstract_sections'))
        ),
        'introduction': _clean_text(row.get('introduction')),
        'reference_count': max(int(row.get('ref_cnt') or 0), 0),
        'authors': _text_array(row.get('authors')),
        'publish_date': publish_date,
        'nlm_ta': _clean_text(row.get('nlm_ta')),
        'journal_title': _clean_text(row.get('journal_title')),
        'issn_epub': _clean_text(row.get('issn_epub')),
        'issn_ppub': _clean_text(row.get('issn_ppub')),
        'journal_publisher_id': _clean_text(row.get('journal_publisher_id')),
        'categories': categories,
        'vector': _clean_text(row.get('vector')),
        '_fallback_publish_date': fallback,
    }


def normalize_pubmed_citation_row(
    row: dict[str, Any],
) -> Optional[dict[str, Any]]:
    by_pmcid = normalize_pmcid(row.get('by_pmcid'))
    if by_pmcid is None:
        return None
    pub_ids = _json_object(row.get('pub_ids_json')) or {}
    pmcid = normalize_pmcid(
        pub_ids.get('pmcid') or pub_ids.get('pmc') or pub_ids.get('pmcid-ver')
    )
    pmid = normalize_pmid(pub_ids.get('pmid'))
    doi = normalize_doi(pub_ids.get('doi'))
    if pmcid is None and pmid is None and doi is None:
        return None
    return {
        'by_pmcid': by_pmcid,
        'pmcid': pmcid,
        'pmid': pmid,
        'doi': doi,
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding='utf-8'))


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(state, indent=2, sort_keys=True),
        encoding='utf-8',
    )


def target_conninfo() -> str:
    return build_target_conninfo()


def build_target_conninfo(
    *,
    host_override: Optional[str] = None,
    port_override: Optional[str] = None,
    user_override: Optional[str] = None,
    password_override: Optional[str] = None,
    db_override: Optional[str] = None,
    application_name: str = 'legacy_main_source_backfill',
) -> str:
    load_root_env()
    user = user_override or os.getenv('POSTGRES_USER')
    password = password_override or os.getenv('POSTGRES_PASSWORD')
    dbname = db_override or os.getenv('POSTGRES_DB')
    nodes = os.getenv('POSTGRES_NODES')
    host = host_override or os.getenv('POSTGRES_HOST')
    port = port_override or os.getenv('POSTGRES_PORT')
    if nodes and not host_override:
        first = nodes.split(',', 1)[0].strip()
        host, port = first.rsplit(':', 1) if ':' in first else (first, port)
    if not all([user, password, dbname, host, port]):
        raise RuntimeError('Target PostgreSQL environment is incomplete.')
    return make_conninfo(
        '',
        host=host,
        port=port,
        user=user,
        password=password,
        dbname=dbname,
        application_name=application_name,
    )


def _legacy_psql_command(host: str, db: str) -> list[str]:
    remote = (
        'sudo -n -u postgres psql '
        '-X -qAt -v ON_ERROR_STOP=1 -P pager=off '
        f'-d {shlex.quote(db)}'
    )
    return ['ssh', host, remote]


def legacy_query_text(host: str, db: str, sql: str) -> str:
    proc = subprocess.run(
        _legacy_psql_command(host, db),
        input=f'SET statement_timeout = 0;\n{sql}\n',
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or 'legacy psql failed')
    return proc.stdout


def stream_legacy_json(
    *,
    host: str,
    db: str,
    select_sql: str,
) -> Iterator[dict[str, Any]]:
    sql = f'SET statement_timeout = 0;\n{select_sql}\n'
    proc = subprocess.Popen(
        _legacy_psql_command(host, db),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(sql)
    proc.stdin.close()
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)
    finally:
        stderr = proc.stderr.read() if proc.stderr is not None else ''
        returncode = proc.wait()
        if returncode != 0:
            raise RuntimeError(stderr.strip() or 'legacy stream failed')


def stream_legacy_arxiv_missing_json(
    *,
    host: str,
    db: str,
    target_ids: Sequence[str],
    last_id: int,
    limit: Optional[int],
) -> Iterator[dict[str, Any]]:
    sql_parts = [
        'SET statement_timeout = 0;',
        'CREATE TEMP TABLE target_arxiv_existing (paper_id text PRIMARY KEY);',
        'COPY target_arxiv_existing(paper_id) FROM STDIN;',
    ]
    sql_parts.extend(target_ids)
    sql_parts.append('\\.')
    sql_parts.append(arxiv_missing_select_sql(last_id=last_id, limit=limit))
    sql = '\n'.join(sql_parts) + '\n'

    proc = subprocess.Popen(
        _legacy_psql_command(host, db),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(sql)
    proc.stdin.close()
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)
    finally:
        stderr = proc.stderr.read() if proc.stderr is not None else ''
        returncode = proc.wait()
        if returncode != 0:
            raise RuntimeError(stderr.strip() or 'legacy stream failed')


def stream_legacy_pubmed_needed_json(
    *,
    host: str,
    db: str,
    target_pmcids: Sequence[int],
    refresh_pmcids: Sequence[int],
    last_id: int,
    limit: Optional[int],
) -> Iterator[dict[str, Any]]:
    sql_parts = [
        'SET statement_timeout = 0;',
        'CREATE TEMP TABLE target_pubmed_existing (pmcid bigint PRIMARY KEY);',
        'COPY target_pubmed_existing(pmcid) FROM STDIN;',
    ]
    sql_parts.extend(str(pmcid) for pmcid in target_pmcids)
    sql_parts.append('\\.')
    sql_parts.append(
        'CREATE TEMP TABLE target_pubmed_refresh (pmcid bigint PRIMARY KEY);'
    )
    sql_parts.append('COPY target_pubmed_refresh(pmcid) FROM STDIN;')
    sql_parts.extend(str(pmcid) for pmcid in refresh_pmcids)
    sql_parts.append('\\.')
    sql_parts.append(pubmed_needed_select_sql(last_id=last_id, limit=limit))
    sql = '\n'.join(sql_parts) + '\n'

    proc = subprocess.Popen(
        _legacy_psql_command(host, db),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(sql)
    proc.stdin.close()
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)
    finally:
        stderr = proc.stderr.read() if proc.stderr is not None else ''
        returncode = proc.wait()
        if returncode != 0:
            raise RuntimeError(stderr.strip() or 'legacy stream failed')


def stream_legacy_pubmed_missing_json(
    *,
    host: str,
    db: str,
    target_pmcids: Sequence[int],
    last_id: int,
    limit: Optional[int],
) -> Iterator[dict[str, Any]]:
    sql_parts = [
        'SET statement_timeout = 0;',
        'CREATE TEMP TABLE target_pubmed_existing (pmcid bigint PRIMARY KEY);',
        'COPY target_pubmed_existing(pmcid) FROM STDIN;',
    ]
    sql_parts.extend(str(pmcid) for pmcid in target_pmcids)
    sql_parts.append('\\.')
    sql_parts.append(pubmed_missing_select_sql(last_id=last_id, limit=limit))
    sql = '\n'.join(sql_parts) + '\n'

    proc = subprocess.Popen(
        _legacy_psql_command(host, db),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(sql)
    proc.stdin.close()
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)
    finally:
        stderr = proc.stderr.read() if proc.stderr is not None else ''
        returncode = proc.wait()
        if returncode != 0:
            raise RuntimeError(stderr.strip() or 'legacy stream failed')


def select_as_json(inner_sql: str) -> str:
    return f"""
        SELECT row_to_json(source_row)::text
        FROM (
            {inner_sql}
        ) AS source_row
    """.strip()


def source_limit_clause(limit: Optional[int]) -> str:
    return f'LIMIT {int(limit)}' if limit and limit > 0 else ''


def sql_dollar_quote(value: str) -> str:
    tag = 'legacy_json'
    while f'${tag}$' in value:
        tag = f'{tag}_x'
    return f'${tag}${value}${tag}$'


def arxiv_select_sql(
    *,
    last_id: int,
    limit: Optional[int],
    include_vectors: bool,
) -> str:
    vector_join = (
        'LEFT JOIN public.ts_arxiv_embed_abstract_srv AS vector_source '
        'ON vector_source.id = arxiv.id'
        if include_vectors else ''
    )
    vector_expr = (
        'vector_source.vector::text AS vector'
        if include_vectors else 'NULL::text AS vector'
    )
    return select_as_json(f"""
        SELECT
            arxiv.id AS source_id,
            arxiv.paper_id,
            arxiv.submitter,
            arxiv.authors,
            arxiv.title,
            arxiv.comments,
            arxiv.journal_ref,
            arxiv.doi,
            arxiv.report_no,
            arxiv.categories,
            arxiv.categories_flat,
            arxiv.versions,
            arxiv.license,
            arxiv.abstract,
            arxiv.citation_count,
            arxiv.ads_bibcode,
            arxiv.pub_date_year_month,
            arxiv.orgs_ror,
            arxiv.orgs_nk,
            arxiv.organizations,
            sections.introduction_text AS introduction,
            {vector_expr}
        FROM public.ts_arxiv AS arxiv
        LEFT JOIN public.ts_arxiv_sections AS sections
          ON sections.id = arxiv.id
        {vector_join}
        WHERE arxiv.id > {int(last_id)}
        ORDER BY arxiv.id
        {source_limit_clause(limit)}
    """)


def arxiv_missing_select_sql(
    *,
    last_id: int,
    limit: Optional[int],
) -> str:
    return select_as_json(f"""
        SELECT
            arxiv.id AS source_id,
            arxiv.paper_id,
            arxiv.submitter,
            arxiv.authors,
            arxiv.title,
            arxiv.comments,
            arxiv.journal_ref,
            arxiv.doi,
            arxiv.report_no,
            arxiv.categories,
            arxiv.categories_flat,
            arxiv.versions,
            arxiv.license,
            arxiv.abstract,
            arxiv.citation_count,
            arxiv.ads_bibcode,
            arxiv.pub_date_year_month,
            arxiv.orgs_ror,
            arxiv.orgs_nk,
            arxiv.organizations,
            sections.introduction_text AS introduction,
            NULL::text AS vector
        FROM public.ts_arxiv AS arxiv
        LEFT JOIN public.ts_arxiv_sections AS sections
          ON sections.id = arxiv.id
        WHERE arxiv.id > {int(last_id)}
          AND NOT EXISTS (
              SELECT 1
              FROM target_arxiv_existing AS target
              WHERE target.paper_id = arxiv.paper_id
          )
        ORDER BY arxiv.id
        {source_limit_clause(limit)}
    """)


def arxiv_vector_select_sql(ids: Sequence[str]) -> str:
    ids_json = sql_dollar_quote(json.dumps(list(ids), ensure_ascii=False))
    return select_as_json(f"""
        SELECT
            arxiv.paper_id AS id,
            vector_source.vector::text AS vector
        FROM jsonb_array_elements_text({ids_json}::jsonb)
             WITH ORDINALITY AS requested(paper_id, ord)
        JOIN public.ts_arxiv AS arxiv
          ON arxiv.paper_id = requested.paper_id
        JOIN public.ts_arxiv_embed_abstract_srv AS vector_source
          ON vector_source.id = arxiv.id
        ORDER BY requested.ord
    """)


def pubmed_article_select_sql(
    *,
    last_id: int,
    limit: Optional[int],
    include_vectors: bool,
    extra_where_sql: str = '',
) -> str:
    vector_join = (
        'LEFT JOIN pubmed.ts_pubmed_embed_abstract_srv AS vector_source '
        'ON vector_source.article_id = article.article_id'
        if include_vectors else ''
    )
    vector_expr = (
        'vector_source.vector::text AS vector'
        if include_vectors else 'NULL::text AS vector'
    )
    return select_as_json(f"""
        SELECT
            article.article_id AS source_id,
            article.article_uuid,
            article.pmid,
            article.pmcid,
            article.doi,
            article.publisher_id_raw,
            article.article_type_raw,
            article.title,
            article.checksum_sha256,
            article.dates_json,
            article.subjects_json,
            article.keywords,
            article.copyright_statement,
            article.copyright_year,
            article.license_text,
            article.license_href,
            article.license_type,
            article.holder,
            article.permissions_extras,
            article.stored_files_json,
            article.processing_status,
            article.funding_statements,
            article.funders_json,
            article.self_uris_json,
            article.supplementary_json,
            article.isbn,
            journal.nlm_ta,
            journal.title AS journal_title,
            journal.issn_epub,
            journal.issn_ppub,
            journal.publisher_id AS journal_publisher_id,
            abstract_row.abstract_text,
            abstract_sections.abstract_sections,
            intro.introduction_text AS introduction,
            category.categories_flat,
            pub_date.pub_date_year,
            pub_date.pub_date_year_month,
            pub_date.pub_date_yyyymmdd,
            counts.ref_cnt,
            authors.authors,
            {vector_expr}
        FROM pubmed.ts_pubmed_articles AS article
        LEFT JOIN pubmed.ts_pubmed_journals AS journal
          ON journal.journal_id = article.journal_id
        LEFT JOIN pubmed.ts_pubmed_article_abstracts AS abstract_row
          ON abstract_row.article_id = article.article_id
        LEFT JOIN LATERAL (
            SELECT string_agg(
                CASE
                    WHEN btrim(COALESCE(section.title, '')) = ''
                    THEN section.text
                    ELSE section.title || E'\\n' || section.text
                END,
                E'\\n\\n'
                ORDER BY section.lang, section.order_no
            ) AS abstract_sections
            FROM pubmed.ts_pubmed_article_abstract_sections AS section
            WHERE section.article_id = article.article_id
              AND btrim(COALESCE(section.text, '')) <> ''
        ) AS abstract_sections ON TRUE
        LEFT JOIN pubmed.ts_pubmed_article_introductions AS intro
          ON intro.article_id = article.article_id
        LEFT JOIN pubmed.ts_pubmed_article_categories AS category
          ON category.article_id = article.article_id
        LEFT JOIN pubmed.ts_pubmed_article_pub_date AS pub_date
          ON pub_date.article_id = article.article_id
        LEFT JOIN pubmed.ts_pubmed_article_counts AS counts
          ON counts.article_id = article.article_id
        LEFT JOIN LATERAL (
            SELECT array_agg(author_name ORDER BY author_idx) AS authors
            FROM (
                SELECT
                    author.author_idx,
                    NULLIF(
                        btrim(concat_ws(
                            ' ',
                            NULLIF(author.given_raw, ''),
                            NULLIF(author.surname_raw, '')
                        )),
                        ''
                    ) AS author_name
                FROM pubmed.ts_pubmed_article_authors_raw AS author
                WHERE author.article_id = article.article_id
            ) AS names
            WHERE author_name IS NOT NULL
        ) AS authors ON TRUE
        {vector_join}
        WHERE article.article_id > {int(last_id)}
        {extra_where_sql}
        ORDER BY article.article_id
        {source_limit_clause(limit)}
    """)


def pubmed_needed_select_sql(
    *,
    last_id: int,
    limit: Optional[int],
) -> str:
    normalized_pmcid = (
        "NULLIF(regexp_replace(COALESCE(article.pmcid, ''), "
        "'\\D', '', 'g'), '')::bigint"
    )
    return pubmed_article_select_sql(
        last_id=last_id,
        limit=limit,
        include_vectors=False,
        extra_where_sql=f"""
          AND {normalized_pmcid} IS NOT NULL
          AND (
              NOT EXISTS (
                  SELECT 1
                  FROM target_pubmed_existing AS target
                  WHERE target.pmcid = {normalized_pmcid}
              )
              OR EXISTS (
                  SELECT 1
                  FROM target_pubmed_refresh AS refresh
                  WHERE refresh.pmcid = {normalized_pmcid}
              )
          )
        """,
    )


def pubmed_missing_select_sql(
    *,
    last_id: int,
    limit: Optional[int],
) -> str:
    normalized_pmcid = (
        "NULLIF(regexp_replace(COALESCE(article.pmcid, ''), "
        "'\\D', '', 'g'), '')::bigint"
    )
    return pubmed_article_select_sql(
        last_id=last_id,
        limit=limit,
        include_vectors=False,
        extra_where_sql=f"""
          AND {normalized_pmcid} IS NOT NULL
          AND NOT EXISTS (
              SELECT 1
              FROM target_pubmed_existing AS target
              WHERE target.pmcid = {normalized_pmcid}
          )
        """,
    )


def pubmed_tail_select_sql(
    *,
    last_id: int,
    limit: Optional[int],
    min_pmcid: int,
    include_vectors: bool,
) -> str:
    normalized_pmcid = (
        "NULLIF(regexp_replace(COALESCE(article.pmcid, ''), "
        "'\\D', '', 'g'), '')::bigint"
    )
    return pubmed_article_select_sql(
        last_id=last_id,
        limit=limit,
        include_vectors=include_vectors,
        extra_where_sql=f"""
          AND {normalized_pmcid} > {int(min_pmcid)}
        """,
    )


def pubmed_vector_select_sql(pmcids: Sequence[int]) -> str:
    pmcids_json = sql_dollar_quote(json.dumps(list(pmcids)))
    return select_as_json(f"""
        SELECT
            article.pmcid::bigint AS pmcid,
            vector_source.vector::text AS vector
        FROM jsonb_array_elements_text({pmcids_json}::jsonb)
             WITH ORDINALITY AS requested(pmcid, ord)
        JOIN pubmed.ts_pubmed_articles AS article
          ON article.pmcid = requested.pmcid
        JOIN pubmed.ts_pubmed_embed_abstract_srv AS vector_source
          ON vector_source.article_id = article.article_id
        ORDER BY requested.ord
    """)


def pubmed_citation_select_sql(
    *,
    last_article_id: int,
    last_ref_idx: int,
    limit: Optional[int],
) -> str:
    return select_as_json(f"""
        SELECT
            refs.article_id AS source_article_id,
            refs.ref_idx AS source_ref_idx,
            article.pmcid AS by_pmcid,
            refs.pub_ids_json
        FROM pubmed.ts_pubmed_article_references_raw AS refs
        JOIN pubmed.ts_pubmed_articles AS article
          ON article.article_id = refs.article_id
        WHERE (refs.article_id, refs.ref_idx)
              > ({int(last_article_id)}, {int(last_ref_idx)})
        ORDER BY refs.article_id, refs.ref_idx
        {source_limit_clause(limit)}
    """)


def arxiv_org_select_sql(last_id: int, limit: Optional[int]) -> str:
    return select_as_json(f"""
        SELECT
            id AS source_id,
            rorid AS ror_id,
            nkid AS nk_id,
            name,
            country,
            brandid AS brand_id
        FROM public.ts_arxiv_orgs
        WHERE id > {int(last_id)}
        ORDER BY id
        {source_limit_clause(limit)}
    """)


def pubmed_journal_select_sql(last_id: int, limit: Optional[int]) -> str:
    return select_as_json(f"""
        SELECT
            journal_id AS source_id,
            nlm_ta,
            title,
            issn_epub,
            issn_ppub,
            publisher_id
        FROM pubmed.ts_pubmed_journals
        WHERE journal_id > {int(last_id)}
        ORDER BY journal_id
        {source_limit_clause(limit)}
    """)


UPSERT_ARXIV_SQL = f"""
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
            citation_count integer,
            ads_bibcode text,
            publish_date integer,
            orgs_ror jsonb,
            orgs_nk jsonb,
            organizations text,
            introduction text
        )
    ),
    prepared AS (
        SELECT
            NULLIF(btrim(id), '')::citext AS id,
            COALESCE(NULLIF(btrim(submitter), ''), '') AS submitter,
            COALESCE((
                SELECT array_agg(btrim(value) ORDER BY ordinality)
                FROM jsonb_array_elements_text(COALESCE(authors, '[]'::jsonb))
                    WITH ORDINALITY AS author(value, ordinality)
                WHERE btrim(value) <> ''
            ), ARRAY[]::text[]) AS authors,
            COALESCE(NULLIF(btrim(title), ''), '') AS title,
            COALESCE(NULLIF(btrim(comments), ''), '') AS comments,
            COALESCE(NULLIF(btrim(journal_ref), ''), '') AS journal_ref,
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
            citation_count,
            NULLIF(btrim(ads_bibcode), '') AS ads_bibcode,
            publish_date,
            COALESCE((
                SELECT array_agg(btrim(value) ORDER BY ordinality)
                FROM jsonb_array_elements_text(COALESCE(orgs_ror, '[]'::jsonb))
                    WITH ORDINALITY AS org(value, ordinality)
                WHERE btrim(value) <> ''
            ), ARRAY[]::text[]) AS orgs_ror,
            COALESCE((
                SELECT array_agg(btrim(value) ORDER BY ordinality)
                FROM jsonb_array_elements_text(COALESCE(orgs_nk, '[]'::jsonb))
                    WITH ORDINALITY AS org(value, ordinality)
                WHERE btrim(value) <> ''
            ), ARRAY[]::text[]) AS orgs_nk,
            COALESCE(NULLIF(btrim(organizations), ''), '') AS organizations,
            COALESCE(NULLIF(btrim(introduction), ''), '') AS introduction
        FROM raw
    ),
    upserted AS (
        INSERT INTO {ARXIV_TABLE} AS existing (
            id, submitter, authors, title, comments, journal_ref, doi,
            report_no, categories, version, license, abstract,
            citation_count, ads_bibcode, publish_date, orgs_ror, orgs_nk,
            organizations, introduction, updated_at
        )
        SELECT
            id, submitter, authors, title, comments, journal_ref, doi,
            report_no, categories, version, license, abstract,
            citation_count, ads_bibcode, publish_date, orgs_ror, orgs_nk,
            organizations, introduction, CURRENT_TIMESTAMP
        FROM prepared
        WHERE id IS NOT NULL
          AND publish_date IS NOT NULL
          AND cardinality(categories) > 0
        ON CONFLICT (id) DO UPDATE SET
            submitter = COALESCE(
                NULLIF(existing.submitter, ''),
                NULLIF(EXCLUDED.submitter, ''),
                existing.submitter
            ),
            authors = CASE
                WHEN cardinality(existing.authors) = 0
                 AND cardinality(EXCLUDED.authors) > 0
                THEN EXCLUDED.authors
                ELSE existing.authors
            END,
            title = COALESCE(
                NULLIF(existing.title, ''),
                NULLIF(EXCLUDED.title, ''),
                existing.title
            ),
            comments = COALESCE(
                NULLIF(existing.comments, ''),
                NULLIF(EXCLUDED.comments, ''),
                existing.comments
            ),
            journal_ref = COALESCE(
                NULLIF(existing.journal_ref, ''),
                NULLIF(EXCLUDED.journal_ref, ''),
                existing.journal_ref
            ),
            doi = COALESCE(
                NULLIF(existing.doi, ''),
                NULLIF(EXCLUDED.doi, ''),
                existing.doi
            ),
            report_no = COALESCE(
                NULLIF(existing.report_no, ''),
                NULLIF(EXCLUDED.report_no, ''),
                existing.report_no
            ),
            categories = CASE
                WHEN cardinality(existing.categories) = 0
                 AND cardinality(EXCLUDED.categories) > 0
                THEN EXCLUDED.categories
                ELSE existing.categories
            END,
            version = GREATEST(EXCLUDED.version, existing.version),
            license = COALESCE(
                NULLIF(existing.license, ''),
                NULLIF(EXCLUDED.license, ''),
                existing.license
            ),
            abstract = COALESCE(
                NULLIF(existing.abstract, ''),
                NULLIF(EXCLUDED.abstract, ''),
                existing.abstract
            ),
            citation_count = GREATEST(
                COALESCE(existing.citation_count, 0),
                COALESCE(EXCLUDED.citation_count, 0)
            ),
            ads_bibcode = COALESCE(
                NULLIF(existing.ads_bibcode, ''),
                NULLIF(EXCLUDED.ads_bibcode, ''),
                existing.ads_bibcode
            ),
            publish_date = existing.publish_date,
            orgs_ror = CASE
                WHEN cardinality(EXCLUDED.orgs_ror) > 0
                THEN (
                    SELECT COALESCE(array_agg(value ORDER BY first_ord), ARRAY[]::text[])
                    FROM (
                        SELECT value, MIN(ord) AS first_ord
                        FROM unnest(existing.orgs_ror || EXCLUDED.orgs_ror)
                            WITH ORDINALITY AS item(value, ord)
                        WHERE btrim(value) <> ''
                        GROUP BY value
                    ) AS deduped
                )
                ELSE existing.orgs_ror
            END,
            orgs_nk = CASE
                WHEN cardinality(EXCLUDED.orgs_nk) > 0
                THEN (
                    SELECT COALESCE(array_agg(value ORDER BY first_ord), ARRAY[]::text[])
                    FROM (
                        SELECT value, MIN(ord) AS first_ord
                        FROM unnest(existing.orgs_nk || EXCLUDED.orgs_nk)
                            WITH ORDINALITY AS item(value, ord)
                        WHERE btrim(value) <> ''
                        GROUP BY value
                    ) AS deduped
                )
                ELSE existing.orgs_nk
            END,
            organizations = COALESCE(
                NULLIF(existing.organizations, ''),
                NULLIF(EXCLUDED.organizations, ''),
                existing.organizations
            ),
            introduction = COALESCE(
                NULLIF(existing.introduction, ''),
                NULLIF(EXCLUDED.introduction, ''),
                existing.introduction
            ),
            updated_at = CURRENT_TIMESTAMP
        WHERE (
            NULLIF(existing.submitter, '') IS NULL
            AND NULLIF(EXCLUDED.submitter, '') IS NOT NULL
        ) OR (
            cardinality(existing.authors) = 0
            AND cardinality(EXCLUDED.authors) > 0
        ) OR (
            NULLIF(existing.title, '') IS NULL
            AND NULLIF(EXCLUDED.title, '') IS NOT NULL
        ) OR (
            NULLIF(existing.comments, '') IS NULL
            AND NULLIF(EXCLUDED.comments, '') IS NOT NULL
        ) OR (
            NULLIF(existing.journal_ref, '') IS NULL
            AND NULLIF(EXCLUDED.journal_ref, '') IS NOT NULL
        ) OR (
            NULLIF(existing.doi, '') IS NULL
            AND NULLIF(EXCLUDED.doi, '') IS NOT NULL
        ) OR (
            NULLIF(existing.report_no, '') IS NULL
            AND NULLIF(EXCLUDED.report_no, '') IS NOT NULL
        ) OR (
            NULLIF(existing.license, '') IS NULL
            AND NULLIF(EXCLUDED.license, '') IS NOT NULL
        ) OR (
            NULLIF(existing.abstract, '') IS NULL
            AND NULLIF(EXCLUDED.abstract, '') IS NOT NULL
        ) OR EXCLUDED.version > existing.version
          OR COALESCE(EXCLUDED.citation_count, 0)
             > COALESCE(existing.citation_count, 0)
          OR (
            NULLIF(existing.ads_bibcode, '') IS NULL
            AND NULLIF(EXCLUDED.ads_bibcode, '') IS NOT NULL
        ) OR (
            cardinality(EXCLUDED.orgs_ror) > 0
            AND NOT existing.orgs_ror @> EXCLUDED.orgs_ror
        ) OR (
            cardinality(EXCLUDED.orgs_nk) > 0
            AND NOT existing.orgs_nk @> EXCLUDED.orgs_nk
        ) OR (
            NULLIF(existing.organizations, '') IS NULL
            AND NULLIF(EXCLUDED.organizations, '') IS NOT NULL
        ) OR (
            NULLIF(existing.introduction, '') IS NULL
            AND NULLIF(EXCLUDED.introduction, '') IS NOT NULL
        )
        RETURNING 1
    )
    SELECT COUNT(*)::int AS affected FROM upserted
"""


UPDATE_ARXIV_VECTOR_SQL = f"""
    WITH raw AS (
        SELECT *
        FROM jsonb_to_recordset(%s::jsonb) AS item(id text, vector text)
    ),
    updated AS (
        UPDATE {ARXIV_TABLE} AS article
        SET vector = quantize_to_rabitq8(raw.vector::vector),
            updated_at = CURRENT_TIMESTAMP
        FROM raw
        WHERE article.id = NULLIF(btrim(raw.id), '')::citext
          AND article.vector IS NULL
          AND NULLIF(btrim(raw.vector), '') IS NOT NULL
        RETURNING 1
    )
    SELECT COUNT(*)::int AS affected FROM updated
"""


UPSERT_PUBMED_JOURNAL_SQL = f"""
    WITH raw AS (
        SELECT *
        FROM jsonb_to_recordset(%s::jsonb) AS item(
            nlm_ta text,
            title text,
            issn_epub text,
            issn_ppub text,
            publisher_id text
        )
    ),
    upserted AS (
        INSERT INTO {PUBMED_JOURNAL_TABLE} AS existing (
            nlm_ta, title, issn_epub, issn_ppub, publisher_id
        )
        SELECT
            NULLIF(btrim(nlm_ta), '')::citext,
            NULLIF(btrim(title), ''),
            NULLIF(btrim(issn_epub), ''),
            NULLIF(btrim(issn_ppub), ''),
            NULLIF(btrim(publisher_id), '')
        FROM raw
        WHERE NULLIF(btrim(nlm_ta), '') IS NOT NULL
        ON CONFLICT (nlm_ta) DO UPDATE SET
            title = COALESCE(NULLIF(EXCLUDED.title, ''), existing.title),
            issn_epub = COALESCE(
                NULLIF(EXCLUDED.issn_epub, ''),
                existing.issn_epub
            ),
            issn_ppub = COALESCE(
                NULLIF(EXCLUDED.issn_ppub, ''),
                existing.issn_ppub
            ),
            publisher_id = COALESCE(
                NULLIF(EXCLUDED.publisher_id, ''),
                existing.publisher_id
            )
        RETURNING 1
    )
    SELECT COUNT(*)::int AS affected FROM upserted
"""


UPSERT_PUBMED_SQL = f"""
    WITH raw AS (
        SELECT *
        FROM jsonb_to_recordset(%s::jsonb) AS item(
            article_uuid uuid,
            pmcid bigint,
            pmid bigint,
            doi text,
            publisher_id_raw text,
            article_type_raw text,
            title text,
            checksum_sha256 text,
            dates_json jsonb,
            subjects jsonb,
            copyright_statement text,
            copyright_year text,
            license_text text,
            license_href text,
            license_type text,
            holder text,
            permissions_extras jsonb,
            stored_files_json jsonb,
            processing_status text,
            funding_statements jsonb,
            funders_json jsonb,
            self_uris_json jsonb,
            supplementary_json jsonb,
            isbn text,
            abstract text,
            introduction text,
            reference_count integer,
            authors jsonb,
            publish_date integer,
            nlm_ta text,
            journal_title text,
            categories jsonb
        )
    ),
    prepared AS (
        SELECT
            COALESCE(article_uuid, gen_random_uuid()) AS article_uuid,
            pmcid,
            pmid,
            NULLIF(btrim(doi), '') AS doi,
            NULLIF(btrim(publisher_id_raw), '') AS publisher_id_raw,
            NULLIF(btrim(article_type_raw), '') AS article_type_raw,
            COALESCE(NULLIF(btrim(title), ''), '') AS title,
            NULLIF(btrim(checksum_sha256), '') AS checksum_sha256,
            dates_json,
            subjects,
            NULLIF(btrim(copyright_statement), '') AS copyright_statement,
            NULLIF(btrim(copyright_year), '') AS copyright_year,
            NULLIF(btrim(license_text), '') AS license_text,
            NULLIF(btrim(license_href), '') AS license_href,
            NULLIF(btrim(license_type), '') AS license_type,
            NULLIF(btrim(holder), '') AS holder,
            permissions_extras,
            stored_files_json,
            NULLIF(btrim(processing_status), '') AS processing_status,
            COALESCE((
                SELECT array_agg(btrim(value) ORDER BY ordinality)
                FROM jsonb_array_elements_text(
                    COALESCE(funding_statements, '[]'::jsonb)
                ) WITH ORDINALITY AS statement(value, ordinality)
                WHERE btrim(value) <> ''
            ), ARRAY[]::text[]) AS funding_statements,
            funders_json,
            self_uris_json,
            supplementary_json,
            NULLIF(btrim(isbn), '') AS isbn,
            NULLIF(btrim(abstract), '') AS abstract,
            NULLIF(btrim(introduction), '') AS introduction,
            GREATEST(COALESCE(reference_count, 0), 0) AS reference_count,
            COALESCE((
                SELECT array_agg(btrim(value) ORDER BY ordinality)
                FROM jsonb_array_elements_text(COALESCE(authors, '[]'::jsonb))
                    WITH ORDINALITY AS author(value, ordinality)
                WHERE btrim(value) <> ''
            ), ARRAY[]::text[]) AS authors,
            publish_date,
            NULLIF(btrim(nlm_ta), '')::citext AS nlm_ta,
            NULLIF(btrim(journal_title), '')::citext AS journal_title,
            COALESCE((
                SELECT array_agg(btrim(value) ORDER BY ordinality)
                FROM jsonb_array_elements_text(
                    COALESCE(categories, '[]'::jsonb)
                ) WITH ORDINALITY AS category(value, ordinality)
                WHERE btrim(value) <> ''
            ), ARRAY[]::text[]) AS categories
        FROM raw
        WHERE pmcid IS NOT NULL
          AND publish_date IS NOT NULL
    ),
    safe AS (
        SELECT
            prepared.*,
            CASE
                WHEN pmid IS NOT NULL
                 AND NOT EXISTS (
                    SELECT 1 FROM {PUBMED_TABLE} AS target
                    WHERE target.pmid = prepared.pmid
                      AND target.pmcid <> prepared.pmcid
                 )
                THEN pmid
                ELSE NULL
            END AS safe_pmid,
            CASE
                WHEN doi IS NOT NULL
                 AND NOT EXISTS (
                    SELECT 1 FROM {PUBMED_TABLE} AS target
                    WHERE target.doi = prepared.doi
                      AND target.pmcid <> prepared.pmcid
                 )
                THEN doi
                ELSE NULL
            END AS safe_doi,
            CASE
                WHEN checksum_sha256 IS NOT NULL
                 AND NOT EXISTS (
                    SELECT 1 FROM {PUBMED_TABLE} AS target
                    WHERE target.checksum_sha256 = prepared.checksum_sha256
                      AND target.pmcid <> prepared.pmcid
                 )
                THEN checksum_sha256
                ELSE NULL
            END AS safe_checksum_sha256
        FROM prepared
    ),
    upserted AS (
        INSERT INTO {PUBMED_TABLE} AS existing (
            article_uuid,
            pmcid,
            pmid,
            doi,
            publisher_id_raw,
            article_type_raw,
            title,
            checksum_sha256,
            dates_json,
            subjects,
            copyright_statement,
            copyright_year,
            license_text,
            license_href,
            license_type,
            holder,
            permissions_extras,
            stored_files_json,
            processing_status,
            funding_statements,
            funders_json,
            self_uris_json,
            supplementary_json,
            isbn,
            abstract,
            introduction,
            reference_count,
            authors,
            publish_date,
            nlm_ta,
            journal_title,
            categories,
            updated_at
        )
        SELECT
            article_uuid,
            pmcid,
            safe_pmid,
            safe_doi,
            publisher_id_raw,
            article_type_raw,
            title,
            safe_checksum_sha256,
            dates_json,
            subjects,
            copyright_statement,
            copyright_year,
            license_text,
            license_href,
            license_type,
            holder,
            permissions_extras,
            stored_files_json,
            processing_status,
            funding_statements,
            funders_json,
            self_uris_json,
            supplementary_json,
            isbn,
            abstract,
            introduction,
            reference_count,
            authors,
            publish_date,
            nlm_ta,
            journal_title,
            categories,
            CURRENT_TIMESTAMP
        FROM safe
        ON CONFLICT (pmcid) DO UPDATE SET
            pmid = COALESCE(existing.pmid, EXCLUDED.pmid),
            doi = COALESCE(NULLIF(existing.doi, ''), NULLIF(EXCLUDED.doi, '')),
            publisher_id_raw = COALESCE(
                NULLIF(existing.publisher_id_raw, ''),
                NULLIF(EXCLUDED.publisher_id_raw, ''),
                existing.publisher_id_raw
            ),
            article_type_raw = COALESCE(
                NULLIF(existing.article_type_raw, ''),
                NULLIF(EXCLUDED.article_type_raw, ''),
                existing.article_type_raw
            ),
            title = COALESCE(
                NULLIF(existing.title, ''),
                NULLIF(EXCLUDED.title, ''),
                existing.title
            ),
            checksum_sha256 = COALESCE(
                NULLIF(existing.checksum_sha256, ''),
                NULLIF(EXCLUDED.checksum_sha256, ''),
                existing.checksum_sha256
            ),
            dates_json = CASE
                WHEN EXCLUDED.dates_json IS NULL THEN existing.dates_json
                WHEN existing.dates_json IS NULL
                  OR existing.dates_json = 'null'::jsonb
                THEN EXCLUDED.dates_json
                WHEN jsonb_typeof(existing.dates_json) = 'object'
                  AND jsonb_typeof(EXCLUDED.dates_json) = 'object'
                THEN existing.dates_json || EXCLUDED.dates_json
                ELSE EXCLUDED.dates_json
            END,
            subjects = CASE
                WHEN EXCLUDED.subjects IS NULL THEN existing.subjects
                WHEN existing.subjects IS NULL
                  OR existing.subjects = 'null'::jsonb
                THEN EXCLUDED.subjects
                WHEN jsonb_typeof(existing.subjects) = 'object'
                  AND jsonb_typeof(EXCLUDED.subjects) = 'object'
                THEN existing.subjects || EXCLUDED.subjects
                ELSE EXCLUDED.subjects
            END,
            copyright_statement = COALESCE(
                NULLIF(existing.copyright_statement, ''),
                NULLIF(EXCLUDED.copyright_statement, ''),
                existing.copyright_statement
            ),
            copyright_year = COALESCE(
                NULLIF(existing.copyright_year, ''),
                NULLIF(EXCLUDED.copyright_year, ''),
                existing.copyright_year
            ),
            license_text = COALESCE(
                NULLIF(existing.license_text, ''),
                NULLIF(EXCLUDED.license_text, ''),
                existing.license_text
            ),
            license_href = COALESCE(
                NULLIF(existing.license_href, ''),
                NULLIF(EXCLUDED.license_href, ''),
                existing.license_href
            ),
            license_type = COALESCE(
                NULLIF(existing.license_type, ''),
                NULLIF(EXCLUDED.license_type, ''),
                existing.license_type
            ),
            holder = COALESCE(
                NULLIF(existing.holder, ''),
                NULLIF(EXCLUDED.holder, ''),
                existing.holder
            ),
            permissions_extras = CASE
                WHEN EXCLUDED.permissions_extras IS NULL
                THEN existing.permissions_extras
                WHEN existing.permissions_extras IS NULL
                  OR existing.permissions_extras = 'null'::jsonb
                THEN EXCLUDED.permissions_extras
                WHEN jsonb_typeof(existing.permissions_extras) = 'object'
                  AND jsonb_typeof(EXCLUDED.permissions_extras) = 'object'
                THEN existing.permissions_extras || EXCLUDED.permissions_extras
                ELSE EXCLUDED.permissions_extras
            END,
            stored_files_json = COALESCE(
                existing.stored_files_json,
                EXCLUDED.stored_files_json
            ),
            processing_status = COALESCE(
                NULLIF(existing.processing_status, ''),
                NULLIF(EXCLUDED.processing_status, ''),
                existing.processing_status
            ),
            funding_statements = CASE
                WHEN (
                    existing.funding_statements IS NULL
                    OR cardinality(existing.funding_statements) = 0
                ) AND cardinality(EXCLUDED.funding_statements) > 0
                THEN EXCLUDED.funding_statements
                ELSE existing.funding_statements
            END,
            funders_json = COALESCE(
                existing.funders_json,
                EXCLUDED.funders_json
            ),
            self_uris_json = COALESCE(
                existing.self_uris_json,
                EXCLUDED.self_uris_json
            ),
            supplementary_json = COALESCE(
                existing.supplementary_json,
                EXCLUDED.supplementary_json
            ),
            isbn = COALESCE(NULLIF(existing.isbn, ''), NULLIF(EXCLUDED.isbn, '')),
            abstract = COALESCE(
                NULLIF(existing.abstract, ''),
                NULLIF(EXCLUDED.abstract, ''),
                existing.abstract
            ),
            introduction = COALESCE(
                NULLIF(existing.introduction, ''),
                NULLIF(EXCLUDED.introduction, ''),
                existing.introduction
            ),
            reference_count = GREATEST(
                existing.reference_count,
                EXCLUDED.reference_count
            ),
            authors = CASE
                WHEN cardinality(existing.authors) = 0
                 AND cardinality(EXCLUDED.authors) > 0
                THEN EXCLUDED.authors
                ELSE existing.authors
            END,
            publish_date = CASE
                WHEN existing.publish_date = 17000100
                 AND EXCLUDED.publish_date > 17000100
                THEN EXCLUDED.publish_date
                ELSE existing.publish_date
            END,
            nlm_ta = COALESCE(existing.nlm_ta, EXCLUDED.nlm_ta),
            journal_title = COALESCE(
                existing.journal_title,
                EXCLUDED.journal_title
            ),
            categories = CASE
                WHEN cardinality(EXCLUDED.categories) > 0
                THEN (
                    SELECT COALESCE(array_agg(value ORDER BY first_ord), ARRAY[]::text[])
                    FROM (
                        SELECT value, MIN(ord) AS first_ord
                        FROM unnest(existing.categories || EXCLUDED.categories)
                            WITH ORDINALITY AS item(value, ord)
                        WHERE btrim(value) <> ''
                        GROUP BY value
                    ) AS deduped
                )
                ELSE existing.categories
            END,
            updated_at = CURRENT_TIMESTAMP
        WHERE (
            existing.pmid IS NULL AND EXCLUDED.pmid IS NOT NULL
        ) OR (
            NULLIF(existing.doi, '') IS NULL
            AND NULLIF(EXCLUDED.doi, '') IS NOT NULL
        ) OR (
            NULLIF(existing.publisher_id_raw, '') IS NULL
            AND NULLIF(EXCLUDED.publisher_id_raw, '') IS NOT NULL
        ) OR (
            NULLIF(existing.article_type_raw, '') IS NULL
            AND NULLIF(EXCLUDED.article_type_raw, '') IS NOT NULL
        ) OR (
            NULLIF(existing.title, '') IS NULL
            AND NULLIF(EXCLUDED.title, '') IS NOT NULL
        ) OR (
            NULLIF(existing.checksum_sha256, '') IS NULL
            AND NULLIF(EXCLUDED.checksum_sha256, '') IS NOT NULL
        ) OR (
            EXCLUDED.dates_json IS NOT NULL
            AND (
                existing.dates_json IS NULL
                OR existing.dates_json = 'null'::jsonb
                OR (
                    jsonb_typeof(existing.dates_json) = 'object'
                    AND jsonb_typeof(EXCLUDED.dates_json) = 'object'
                    AND NOT existing.dates_json @> EXCLUDED.dates_json
                )
            )
        ) OR (
            EXCLUDED.subjects IS NOT NULL
            AND (
                existing.subjects IS NULL
                OR existing.subjects = 'null'::jsonb
                OR (
                    jsonb_typeof(existing.subjects) = 'object'
                    AND jsonb_typeof(EXCLUDED.subjects) = 'object'
                    AND NOT existing.subjects @> EXCLUDED.subjects
                )
            )
        ) OR (
            NULLIF(existing.copyright_statement, '') IS NULL
            AND NULLIF(EXCLUDED.copyright_statement, '') IS NOT NULL
        ) OR (
            NULLIF(existing.copyright_year, '') IS NULL
            AND NULLIF(EXCLUDED.copyright_year, '') IS NOT NULL
        ) OR (
            NULLIF(existing.license_text, '') IS NULL
            AND NULLIF(EXCLUDED.license_text, '') IS NOT NULL
        ) OR (
            NULLIF(existing.license_href, '') IS NULL
            AND NULLIF(EXCLUDED.license_href, '') IS NOT NULL
        ) OR (
            NULLIF(existing.license_type, '') IS NULL
            AND NULLIF(EXCLUDED.license_type, '') IS NOT NULL
        ) OR (
            NULLIF(existing.holder, '') IS NULL
            AND NULLIF(EXCLUDED.holder, '') IS NOT NULL
        ) OR (
            EXCLUDED.permissions_extras IS NOT NULL
            AND (
                existing.permissions_extras IS NULL
                OR existing.permissions_extras = 'null'::jsonb
                OR (
                    jsonb_typeof(existing.permissions_extras) = 'object'
                    AND jsonb_typeof(EXCLUDED.permissions_extras) = 'object'
                    AND NOT existing.permissions_extras
                        @> EXCLUDED.permissions_extras
                )
            )
        ) OR (
            existing.stored_files_json IS NULL
            AND EXCLUDED.stored_files_json IS NOT NULL
        ) OR (
            NULLIF(existing.processing_status, '') IS NULL
            AND NULLIF(EXCLUDED.processing_status, '') IS NOT NULL
        ) OR (
            (
                existing.funding_statements IS NULL
                OR cardinality(existing.funding_statements) = 0
            ) AND cardinality(EXCLUDED.funding_statements) > 0
        ) OR (
            existing.funders_json IS NULL
            AND EXCLUDED.funders_json IS NOT NULL
        ) OR (
            existing.self_uris_json IS NULL
            AND EXCLUDED.self_uris_json IS NOT NULL
        ) OR (
            existing.supplementary_json IS NULL
            AND EXCLUDED.supplementary_json IS NOT NULL
        ) OR (
            NULLIF(existing.isbn, '') IS NULL
            AND NULLIF(EXCLUDED.isbn, '') IS NOT NULL
        ) OR (
            NULLIF(existing.abstract, '') IS NULL
            AND NULLIF(EXCLUDED.abstract, '') IS NOT NULL
        ) OR (
            NULLIF(existing.introduction, '') IS NULL
            AND NULLIF(EXCLUDED.introduction, '') IS NOT NULL
        ) OR EXCLUDED.reference_count > existing.reference_count
          OR (
            cardinality(existing.authors) = 0
            AND cardinality(EXCLUDED.authors) > 0
        ) OR (
            existing.publish_date = 17000100
            AND EXCLUDED.publish_date > 17000100
        ) OR (
            existing.nlm_ta IS NULL
            AND EXCLUDED.nlm_ta IS NOT NULL
        ) OR (
            existing.journal_title IS NULL
            AND EXCLUDED.journal_title IS NOT NULL
        ) OR (
            cardinality(EXCLUDED.categories) > 0
            AND NOT existing.categories @> EXCLUDED.categories
        )
        RETURNING 1
    )
    SELECT COUNT(*)::int AS affected FROM upserted
"""


UPDATE_PUBMED_VECTOR_SQL = f"""
    WITH raw AS (
        SELECT *
        FROM jsonb_to_recordset(%s::jsonb) AS item(pmcid bigint, vector text)
    ),
    updated AS (
        UPDATE {PUBMED_TABLE} AS article
        SET vector = quantize_to_rabitq8(raw.vector::vector),
            updated_at = CURRENT_TIMESTAMP
        FROM raw
        WHERE article.pmcid = raw.pmcid
          AND article.vector IS NULL
          AND NULLIF(btrim(raw.vector), '') IS NOT NULL
        RETURNING 1
    )
    SELECT COUNT(*)::int AS affected FROM updated
"""


UPSERT_PUBMED_CITATION_SQL = f"""
    WITH raw AS (
        SELECT *
        FROM jsonb_to_recordset(%s::jsonb) AS item(
            by_pmcid bigint,
            pmcid bigint,
            pmid bigint,
            doi text
        )
    ),
    inserted AS (
        INSERT INTO {PUBMED_CITATION_TABLE} (by_pmcid, pmcid, pmid, doi)
        SELECT
            by_pmcid,
            pmcid,
            pmid,
            NULLIF(btrim(doi), '')
        FROM raw
        WHERE by_pmcid IS NOT NULL
          AND (pmcid IS NOT NULL OR pmid IS NOT NULL OR NULLIF(btrim(doi), '') IS NOT NULL)
        ON CONFLICT DO NOTHING
        RETURNING 1
    )
    SELECT COUNT(*)::int AS affected FROM inserted
"""


UPSERT_ARXIV_ORG_BY_ROR_SQL = f"""
    WITH raw AS (
        SELECT *
        FROM jsonb_to_recordset(%s::jsonb) AS item(
            ror_id text,
            nk_id text,
            name text,
            country text,
            brand_id text
        )
    ),
    upserted AS (
        INSERT INTO {ARXIV_ORG_TABLE} AS existing (
            ror_id, nk_id, name, country, brand_id, updated_at
        )
        SELECT
            NULLIF(btrim(ror_id), ''),
            NULLIF(btrim(nk_id), ''),
            COALESCE(NULLIF(btrim(name), ''), ''),
            NULLIF(btrim(country), ''),
            NULLIF(btrim(brand_id), ''),
            CURRENT_TIMESTAMP
        FROM raw
        WHERE NULLIF(btrim(ror_id), '') IS NOT NULL
          AND NULLIF(btrim(name), '') IS NOT NULL
        ON CONFLICT (ror_id) WHERE ror_id IS NOT NULL DO UPDATE SET
            nk_id = COALESCE(NULLIF(EXCLUDED.nk_id, ''), existing.nk_id),
            name = COALESCE(NULLIF(EXCLUDED.name, ''), existing.name),
            country = COALESCE(
                NULLIF(EXCLUDED.country, ''),
                existing.country
            ),
            brand_id = COALESCE(
                NULLIF(EXCLUDED.brand_id, ''),
                existing.brand_id
            ),
            updated_at = CURRENT_TIMESTAMP
        RETURNING 1
    )
    SELECT COUNT(*)::int AS affected FROM upserted
"""


UPSERT_ARXIV_ORG_BY_NK_SQL = f"""
    WITH raw AS (
        SELECT *
        FROM jsonb_to_recordset(%s::jsonb) AS item(
            ror_id text,
            nk_id text,
            name text,
            country text,
            brand_id text
        )
    ),
    upserted AS (
        INSERT INTO {ARXIV_ORG_TABLE} AS existing (
            ror_id, nk_id, name, country, brand_id, updated_at
        )
        SELECT
            NULLIF(btrim(ror_id), ''),
            NULLIF(btrim(nk_id), ''),
            COALESCE(NULLIF(btrim(name), ''), ''),
            NULLIF(btrim(country), ''),
            NULLIF(btrim(brand_id), ''),
            CURRENT_TIMESTAMP
        FROM raw
        WHERE NULLIF(btrim(ror_id), '') IS NULL
          AND NULLIF(btrim(nk_id), '') IS NOT NULL
          AND NULLIF(btrim(name), '') IS NOT NULL
        ON CONFLICT (nk_id) WHERE nk_id IS NOT NULL DO UPDATE SET
            name = COALESCE(NULLIF(EXCLUDED.name, ''), existing.name),
            country = COALESCE(
                NULLIF(EXCLUDED.country, ''),
                existing.country
            ),
            brand_id = COALESCE(
                NULLIF(EXCLUDED.brand_id, ''),
                existing.brand_id
            ),
            updated_at = CURRENT_TIMESTAMP
        RETURNING 1
    )
    SELECT COUNT(*)::int AS affected FROM upserted
"""


def execute_count(
    conn: psycopg.Connection,
    sql: str,
    rows: Sequence[dict[str, Any]],
) -> int:
    if not rows:
        return 0
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, (json.dumps(rows, ensure_ascii=False),))
        result = cur.fetchone()
    return int(result['affected']) if result else 0


def dedupe_by_key(
    rows: Sequence[dict[str, Any]],
    key: str,
) -> list[dict[str, Any]]:
    deduped: dict[Any, dict[str, Any]] = {}
    for row in rows:
        value = row.get(key)
        if value is None:
            continue
        normalized = str(value).lower()
        current = deduped.get(normalized, {})
        merged = dict(current)
        for item_key, item_value in row.items():
            if item_value not in (None, '', [], {}):
                merged[item_key] = item_value
            elif item_key not in merged:
                merged[item_key] = item_value
        deduped[normalized] = merged
    return list(deduped.values())


def update_vectors_with_fallback(
    conn: psycopg.Connection,
    sql: str,
    rows: Sequence[dict[str, Any]],
) -> int:
    vector_rows = [row for row in rows if row.get('vector')]
    if not vector_rows:
        return 0
    try:
        return execute_count(conn, sql, vector_rows)
    except Exception as exc:
        LOGGER.warning('Batch vector update failed, retrying row-by-row: %s', exc)
        conn.rollback()
    affected = 0
    for row in vector_rows:
        try:
            affected += execute_count(conn, sql, [row])
            conn.commit()
        except Exception as exc:
            conn.rollback()
            LOGGER.warning('Skipping invalid vector for %s: %s', row, exc)
    return affected


def resolve_pubmed_journal_keys(
    conn: psycopg.Connection,
    rows: Sequence[dict[str, Any]],
    cache: dict[str, Optional[str]],
) -> list[dict[str, Any]]:
    journals: dict[str, dict[str, Any]] = {}
    with conn.cursor(row_factory=dict_row) as cur:
        for row in rows:
            title = row.get('journal_title')
            nlm_ta = row.get('nlm_ta')
            if not nlm_ta and title:
                cached = cache.get(title)
                if title not in cache:
                    cur.execute(
                        f'SELECT nlm_ta::text AS nlm_ta '
                        f'FROM {PUBMED_JOURNAL_TABLE} '
                        'WHERE title = %s '
                        'ORDER BY nlm_ta::text LIMIT 1',
                        (title,),
                    )
                    found = cur.fetchone()
                    cached = found['nlm_ta'] if found else None
                    if not cached:
                        cached = _journal_title_hash_key(title)
                    cache[title] = cached
                nlm_ta = cached
                row['nlm_ta'] = nlm_ta
            if not nlm_ta:
                continue
            journals[str(nlm_ta).lower()] = {
                'nlm_ta': nlm_ta,
                'title': title,
                'issn_epub': row.get('issn_epub'),
                'issn_ppub': row.get('issn_ppub'),
                'publisher_id': row.get('journal_publisher_id'),
            }
    return list(journals.values())


def normalize_journal_row(
    row: dict[str, Any],
    conn: psycopg.Connection,
    cache: dict[str, Optional[str]],
) -> Optional[dict[str, Any]]:
    title = _clean_text(row.get('title'))
    nlm_ta = _clean_text(row.get('nlm_ta'))
    if not nlm_ta and title:
        if title not in cache:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f'SELECT nlm_ta::text AS nlm_ta '
                    f'FROM {PUBMED_JOURNAL_TABLE} '
                    'WHERE title = %s '
                    'ORDER BY nlm_ta::text LIMIT 1',
                    (title,),
                )
                found = cur.fetchone()
            cache[title] = found['nlm_ta'] if found else None
        nlm_ta = cache[title] or _journal_title_hash_key(title)
    if not nlm_ta:
        return None
    return {
        'nlm_ta': nlm_ta,
        'title': title,
        'issn_epub': _clean_text(row.get('issn_epub')),
        'issn_ppub': _clean_text(row.get('issn_ppub')),
        'publisher_id': _clean_text(row.get('publisher_id')),
    }


def normalize_arxiv_org_row(row: dict[str, Any]) -> Optional[dict[str, Any]]:
    name = _clean_text(row.get('name'))
    if not name:
        return None
    return {
        'ror_id': _clean_text(row.get('ror_id')),
        'nk_id': _clean_text(row.get('nk_id')),
        'name': name,
        'country': _clean_text(row.get('country')),
        'brand_id': _clean_text(row.get('brand_id')),
    }


def batched(iterable: Iterable[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    batch: list[dict[str, Any]] = []
    for item in iterable:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def process_stream(
    *,
    conn: psycopg.Connection,
    source: str,
    rows: Iterable[dict[str, Any]],
    normalizer: Callable[[dict[str, Any]], Optional[dict[str, Any]]],
    batch_size: int,
    dry_run: bool,
    state: dict[str, Any],
    state_key: str,
    state_getter: Callable[[dict[str, Any]], Any],
    writer: Callable[
        [psycopg.Connection, Sequence[dict[str, Any]], SourceStats],
        None,
    ],
) -> SourceStats:
    stats = SourceStats(source=source)
    for raw_batch in batched(rows, batch_size):
        normalized: list[dict[str, Any]] = []
        last_state = None
        for raw in raw_batch:
            stats.read += 1
            last_state = state_getter(raw)
            payload = normalizer(raw)
            if payload is None:
                stats.skipped += 1
                continue
            if payload.pop('_fallback_publish_date', False):
                stats.fallback_publish_date += 1
            normalized.append(payload)
        stats.normalized += len(normalized)
        if normalized and not dry_run:
            writer(conn, normalized, stats)
            conn.commit()
        if last_state is not None and not dry_run:
            state[state_key] = last_state
            save_state(Path(state['_path']), state)
        LOGGER.info('%s progress %s', source, stats.as_dict())
    return stats


def process_legacy_pages(
    *,
    conn: psycopg.Connection,
    host: str,
    db: str,
    source: str,
    select_builder: Callable[[Any, int], str],
    normalizer: Callable[[dict[str, Any]], Optional[dict[str, Any]]],
    batch_size: int,
    limit: Optional[int],
    dry_run: bool,
    state: dict[str, Any],
    state_key: str,
    default_state: Any,
    state_getter: Callable[[dict[str, Any]], Any],
    writer: Callable[
        [psycopg.Connection, Sequence[dict[str, Any]], SourceStats],
        None,
    ],
) -> SourceStats:
    stats = SourceStats(source=source)
    cursor_state = state.get(state_key, default_state)
    remaining = limit if limit and limit > 0 else None

    while True:
        page_limit = batch_size
        if remaining is not None:
            if remaining <= 0:
                break
            page_limit = min(page_limit, remaining)

        raw_rows = list(stream_legacy_json(
            host=host,
            db=db,
            select_sql=select_builder(cursor_state, page_limit),
        ))
        if not raw_rows:
            break

        normalized: list[dict[str, Any]] = []
        for raw in raw_rows:
            stats.read += 1
            payload = normalizer(raw)
            if payload is None:
                stats.skipped += 1
                continue
            if payload.pop('_fallback_publish_date', False):
                stats.fallback_publish_date += 1
            normalized.append(payload)
        stats.normalized += len(normalized)

        if normalized and not dry_run:
            writer(conn, normalized, stats)
            conn.commit()

        cursor_state = state_getter(raw_rows[-1])
        if not dry_run:
            state[state_key] = cursor_state
            save_state(Path(state['_path']), state)

        if remaining is not None:
            remaining -= len(raw_rows)

        LOGGER.info('%s progress %s', source, stats.as_dict())
        if len(raw_rows) < page_limit:
            break

    return stats


def fetch_target_arxiv_ids(conn: psycopg.Connection) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(f'SELECT id::text AS id FROM {ARXIV_TABLE}')
        return [
            str(row['id']) if isinstance(row, dict) else str(row[0])
            for row in cur.fetchall()
        ]


def process_arxiv_missing(
    *,
    conn: psycopg.Connection,
    host: str,
    db: str,
    batch_size: int,
    limit: Optional[int],
    dry_run: bool,
    state: dict[str, Any],
    state_key: str,
) -> SourceStats:
    LOGGER.info('Loading target arxiv ids for missing-row anti-join.')
    target_ids = fetch_target_arxiv_ids(conn)
    LOGGER.info('Loaded %s target arxiv ids.', len(target_ids))
    rows = stream_legacy_arxiv_missing_json(
        host=host,
        db=db,
        target_ids=target_ids,
        last_id=int(state.get(state_key, 0)),
        limit=limit,
    )
    return process_stream(
        conn=conn,
        source=state_key,
        rows=rows,
        normalizer=normalize_arxiv_row,
        batch_size=batch_size,
        dry_run=dry_run,
        state=state,
        state_key=state_key,
        state_getter=lambda row: int(row['source_id']),
        writer=write_arxiv,
    )


def fetch_target_pubmed_pmcids(conn: psycopg.Connection) -> list[int]:
    with conn.cursor() as cur:
        cur.execute(f'SELECT pmcid FROM {PUBMED_TABLE}')
        return [
            int(row['pmcid']) if isinstance(row, dict) else int(row[0])
            for row in cur.fetchall()
        ]


def fetch_target_pubmed_refresh_pmcids(
    conn: psycopg.Connection,
) -> list[int]:
    with conn.cursor() as cur:
        cur.execute(f"""
            SELECT pmcid
            FROM {PUBMED_TABLE}
            WHERE title IS NULL
               OR btrim(title) = ''
               OR authors IS NULL
               OR cardinality(authors) = 0
               OR categories IS NULL
               OR cardinality(categories) = 0
               OR reference_count = 0
        """)
        return [
            int(row['pmcid']) if isinstance(row, dict) else int(row[0])
            for row in cur.fetchall()
        ]


def fetch_target_pubmed_max_pmcid(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute(f'SELECT COALESCE(MAX(pmcid), 0) FROM {PUBMED_TABLE}')
        row = cur.fetchone()
        value = row['coalesce'] if isinstance(row, dict) else row[0]
        return int(value or 0)


def fetch_legacy_pubmed_tail_start(
    *,
    host: str,
    db: str,
    min_pmcid: int,
) -> int:
    sql = f"""
        SELECT COALESCE(MIN(article_id) - 1, MAX(article_id), 0)
        FROM pubmed.ts_pubmed_articles
        WHERE NULLIF(
            regexp_replace(COALESCE(pmcid, ''), '\\D', '', 'g'),
            ''
        )::bigint > {int(min_pmcid)};
    """
    text = legacy_query_text(host, db, sql).strip()
    return int(text or 0)


def process_pubmed_tail(
    *,
    conn: psycopg.Connection,
    host: str,
    db: str,
    batch_size: int,
    limit: Optional[int],
    dry_run: bool,
    state: dict[str, Any],
    state_key: str,
    journal_cache: dict[str, Optional[str]],
    include_vectors: bool,
) -> SourceStats:
    target_max_pmcid = fetch_target_pubmed_max_pmcid(conn)
    default_state = fetch_legacy_pubmed_tail_start(
        host=host,
        db=db,
        min_pmcid=target_max_pmcid,
    )
    LOGGER.info(
        'PubMed tail source target_max_pmcid=%s default_article_id=%s',
        target_max_pmcid,
        default_state,
    )

    def writer(
        writer_conn: psycopg.Connection,
        writer_rows: Sequence[dict[str, Any]],
        writer_stats: SourceStats,
    ) -> None:
        write_pubmed_articles(
            writer_conn,
            writer_rows,
            writer_stats,
            journal_cache,
        )

    return process_legacy_pages(
        conn=conn,
        host=host,
        db=db,
        source=state_key,
        select_builder=lambda cursor, page_limit: pubmed_tail_select_sql(
            last_id=int(cursor),
            limit=page_limit,
            min_pmcid=target_max_pmcid,
            include_vectors=include_vectors,
        ),
        normalizer=normalize_pubmed_row,
        batch_size=batch_size,
        limit=limit,
        dry_run=dry_run,
        state=state,
        state_key=state_key,
        default_state=default_state,
        state_getter=lambda row: int(row['source_id']),
        writer=writer,
    )


def process_pubmed_missing(
    *,
    conn: psycopg.Connection,
    host: str,
    db: str,
    batch_size: int,
    limit: Optional[int],
    dry_run: bool,
    state: dict[str, Any],
    state_key: str,
    journal_cache: dict[str, Optional[str]],
) -> SourceStats:
    LOGGER.info('Loading target PubMed PMCID set for missing-row scan.')
    target_pmcids = fetch_target_pubmed_pmcids(conn)
    LOGGER.info('Loaded %s target PubMed PMCID values.', len(target_pmcids))

    def writer(
        writer_conn: psycopg.Connection,
        writer_rows: Sequence[dict[str, Any]],
        writer_stats: SourceStats,
    ) -> None:
        write_pubmed_articles(
            writer_conn,
            writer_rows,
            writer_stats,
            journal_cache,
        )

    rows = stream_legacy_pubmed_missing_json(
        host=host,
        db=db,
        target_pmcids=target_pmcids,
        last_id=int(state.get(state_key, 0)),
        limit=limit,
    )
    return process_stream(
        conn=conn,
        source=state_key,
        rows=rows,
        normalizer=normalize_pubmed_row,
        batch_size=batch_size,
        dry_run=dry_run,
        state=state,
        state_key=state_key,
        state_getter=lambda row: int(row['source_id']),
        writer=writer,
    )


def process_pubmed_needed(
    *,
    conn: psycopg.Connection,
    host: str,
    db: str,
    batch_size: int,
    limit: Optional[int],
    dry_run: bool,
    state: dict[str, Any],
    state_key: str,
    journal_cache: dict[str, Optional[str]],
) -> SourceStats:
    LOGGER.info('Loading target PubMed PMCID sets for needed-row scan.')
    target_pmcids = fetch_target_pubmed_pmcids(conn)
    refresh_pmcids = fetch_target_pubmed_refresh_pmcids(conn)
    LOGGER.info(
        'Loaded %s target PubMed PMCID values and %s refresh candidates.',
        len(target_pmcids),
        len(refresh_pmcids),
    )

    def writer(
        writer_conn: psycopg.Connection,
        writer_rows: Sequence[dict[str, Any]],
        writer_stats: SourceStats,
    ) -> None:
        write_pubmed_articles(
            writer_conn,
            writer_rows,
            writer_stats,
            journal_cache,
        )

    rows = stream_legacy_pubmed_needed_json(
        host=host,
        db=db,
        target_pmcids=target_pmcids,
        refresh_pmcids=refresh_pmcids,
        last_id=int(state.get(state_key, 0)),
        limit=limit,
    )
    return process_stream(
        conn=conn,
        source=state_key,
        rows=rows,
        normalizer=normalize_pubmed_row,
        batch_size=batch_size,
        dry_run=dry_run,
        state=state,
        state_key=state_key,
        state_getter=lambda row: int(row['source_id']),
        writer=writer,
    )


def fetch_target_arxiv_vector_holes(
    conn: psycopg.Connection,
    *,
    last_id: str,
    limit: int,
) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT id::text AS id
            FROM {ARXIV_TABLE}
            WHERE vector IS NULL
              AND id > %s::citext
            ORDER BY id
            LIMIT %s
            """,
            (last_id, limit),
        )
        return [
            str(row['id']) if isinstance(row, dict) else str(row[0])
            for row in cur.fetchall()
        ]


def process_arxiv_vector_holes(
    *,
    conn: psycopg.Connection,
    host: str,
    db: str,
    batch_size: int,
    limit: Optional[int],
    dry_run: bool,
    state: dict[str, Any],
    state_key: str,
) -> SourceStats:
    stats = SourceStats(source=state_key)
    cursor_state = str(state.get(state_key, ''))
    remaining = limit if limit and limit > 0 else None

    while True:
        page_limit = batch_size
        if remaining is not None:
            if remaining <= 0:
                break
            page_limit = min(page_limit, remaining)

        target_ids = fetch_target_arxiv_vector_holes(
            conn,
            last_id=cursor_state,
            limit=page_limit,
        )
        if not target_ids:
            break

        stats.read += len(target_ids)
        vector_rows = list(stream_legacy_json(
            host=host,
            db=db,
            select_sql=arxiv_vector_select_sql(target_ids),
        ))
        stats.normalized += len(vector_rows)
        stats.skipped += len(target_ids) - len(vector_rows)

        if vector_rows and not dry_run:
            stats.vector_updated += update_vectors_with_fallback(
                conn,
                UPDATE_ARXIV_VECTOR_SQL,
                vector_rows,
            )
            conn.commit()

        cursor_state = target_ids[-1]
        if not dry_run:
            state[state_key] = cursor_state
            save_state(Path(state['_path']), state)

        if remaining is not None:
            remaining -= len(target_ids)

        LOGGER.info('%s progress %s', state_key, stats.as_dict())
        if len(target_ids) < page_limit:
            break

    return stats


def fetch_target_pubmed_vector_holes(
    conn: psycopg.Connection,
    *,
    last_pmcid: int,
    limit: int,
) -> list[int]:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT pmcid
            FROM {PUBMED_TABLE}
            WHERE vector IS NULL
              AND pmcid > %s
            ORDER BY pmcid
            LIMIT %s
            """,
            (last_pmcid, limit),
        )
        return [
            int(row['pmcid']) if isinstance(row, dict) else int(row[0])
            for row in cur.fetchall()
        ]


def process_pubmed_vector_holes(
    *,
    conn: psycopg.Connection,
    host: str,
    db: str,
    batch_size: int,
    limit: Optional[int],
    dry_run: bool,
    state: dict[str, Any],
    state_key: str,
) -> SourceStats:
    stats = SourceStats(source=state_key)
    cursor_state = int(state.get(state_key, 0))
    remaining = limit if limit and limit > 0 else None

    while True:
        page_limit = batch_size
        if remaining is not None:
            if remaining <= 0:
                break
            page_limit = min(page_limit, remaining)

        target_pmcids = fetch_target_pubmed_vector_holes(
            conn,
            last_pmcid=cursor_state,
            limit=page_limit,
        )
        if not target_pmcids:
            break

        stats.read += len(target_pmcids)
        vector_rows = list(stream_legacy_json(
            host=host,
            db=db,
            select_sql=pubmed_vector_select_sql(target_pmcids),
        ))
        stats.normalized += len(vector_rows)
        stats.skipped += len(target_pmcids) - len(vector_rows)

        if vector_rows and not dry_run:
            stats.vector_updated += update_vectors_with_fallback(
                conn,
                UPDATE_PUBMED_VECTOR_SQL,
                vector_rows,
            )
            conn.commit()

        cursor_state = target_pmcids[-1]
        if not dry_run:
            state[state_key] = cursor_state
            save_state(Path(state['_path']), state)

        if remaining is not None:
            remaining -= len(target_pmcids)

        LOGGER.info('%s progress %s', state_key, stats.as_dict())
        if len(target_pmcids) < page_limit:
            break

    return stats


def write_arxiv(
    conn: psycopg.Connection,
    rows: Sequence[dict[str, Any]],
    stats: SourceStats,
) -> None:
    stats.upserted += execute_count(conn, UPSERT_ARXIV_SQL, rows)
    conn.commit()
    vector_rows = [
        {'id': row['id'], 'vector': row.get('vector')}
        for row in rows
        if row.get('vector')
    ]
    stats.vector_updated += update_vectors_with_fallback(
        conn,
        UPDATE_ARXIV_VECTOR_SQL,
        vector_rows,
    )


def write_pubmed_articles(
    conn: psycopg.Connection,
    rows: Sequence[dict[str, Any]],
    stats: SourceStats,
    journal_cache: dict[str, Optional[str]],
) -> None:
    journals = resolve_pubmed_journal_keys(conn, rows, journal_cache)
    execute_count(
        conn,
        UPSERT_PUBMED_JOURNAL_SQL,
        dedupe_by_key(journals, 'nlm_ta'),
    )
    stats.upserted += execute_count(conn, UPSERT_PUBMED_SQL, rows)
    conn.commit()
    vector_rows = [
        {'pmcid': row['pmcid'], 'vector': row.get('vector')}
        for row in rows
        if row.get('vector')
    ]
    stats.vector_updated += update_vectors_with_fallback(
        conn,
        UPDATE_PUBMED_VECTOR_SQL,
        vector_rows,
    )


def write_pubmed_journals(
    conn: psycopg.Connection,
    rows: Sequence[dict[str, Any]],
    stats: SourceStats,
) -> None:
    stats.upserted += execute_count(
        conn,
        UPSERT_PUBMED_JOURNAL_SQL,
        dedupe_by_key(rows, 'nlm_ta'),
    )


def write_pubmed_citations(
    conn: psycopg.Connection,
    rows: Sequence[dict[str, Any]],
    stats: SourceStats,
) -> None:
    stats.upserted += execute_count(conn, UPSERT_PUBMED_CITATION_SQL, rows)


def write_arxiv_orgs(
    conn: psycopg.Connection,
    rows: Sequence[dict[str, Any]],
    stats: SourceStats,
) -> None:
    stats.upserted += execute_count(conn, UPSERT_ARXIV_ORG_BY_ROR_SQL, rows)
    stats.upserted += execute_count(conn, UPSERT_ARXIV_ORG_BY_NK_SQL, rows)


def run_validation(host: str, db: str, conn: psycopg.Connection) -> None:
    LOGGER.info('Running source normalization validation.')
    sql = """
        SELECT json_build_object(
            'pubmed_rows', COUNT(*),
            'pmid_nonempty', COUNT(*) FILTER (
                WHERE NULLIF(btrim(pmid), '') IS NOT NULL
            ),
            'pmid_digits_after_cleanup', COUNT(*) FILTER (
                WHERE regexp_replace(COALESCE(pmid, ''), '\\D', '', 'g') <> ''
            ),
            'pmid_needs_cleanup', COUNT(*) FILTER (
                WHERE NULLIF(btrim(pmid), '') IS NOT NULL
                  AND btrim(pmid) !~ '^\\d+$'
                  AND regexp_replace(COALESCE(pmid, ''), '\\D', '', 'g') <> ''
            ),
            'empty_title', COUNT(*) FILTER (
                WHERE btrim(COALESCE(title, '')) = ''
            )
        )::text
        FROM pubmed.ts_pubmed_articles;
    """
    print('legacy pubmed normalization:', legacy_query_text(host, db, sql).strip())

    empty_title_sql = """
        SELECT pmcid
        FROM pubmed.ts_pubmed_articles
        WHERE btrim(COALESCE(title, '')) = ''
          AND regexp_replace(COALESCE(pmcid, ''), '\\D', '', 'g') <> ''
        LIMIT 1000;
    """
    pmcids = [
        value for line in legacy_query_text(host, db, empty_title_sql).splitlines()
        if (value := normalize_pmcid(line)) is not None
    ]
    existing = 0
    if pmcids:
        with conn.cursor() as cur:
            cur.execute(
                f'SELECT COUNT(*) FROM {PUBMED_TABLE} '
                'WHERE pmcid = ANY(%s::bigint[])',
                (pmcids,),
            )
            count_row = cur.fetchone()
            existing = int(
                count_row['count'] if isinstance(count_row, dict)
                else count_row[0]
            )
    print(
        'legacy empty-title PMCID sample existing on target:',
        {'sample': len(pmcids), 'existing': existing},
    )

    vector_sql = """
        SELECT json_build_object(
            'arxiv_srv_vectors',
            (SELECT COUNT(*) FROM public.ts_arxiv_embed_abstract_srv),
            'pubmed_srv_vectors',
            (SELECT COUNT(*) FROM pubmed.ts_pubmed_embed_abstract_srv),
            'pubmed_abstract_768_vectors',
            (SELECT COUNT(*) FROM pubmed.ts_pubmed_embed_abstract)
        )::text;
    """
    print('legacy vector sources:', legacy_query_text(host, db, vector_sql).strip())


def parse_sources(value: str) -> list[str]:
    requested = [part.strip() for part in value.split(',') if part.strip()]
    if not requested or requested == ['all']:
        return list(SOURCE_ORDER)
    invalid = sorted(
        set(requested) - set(SOURCE_ORDER) - EXTRA_SOURCES - {'validate'}
    )
    if invalid:
        raise ValueError(f'Unknown source(s): {", ".join(invalid)}')
    return requested


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--legacy-host', default=DEFAULT_LEGACY_HOST)
    parser.add_argument('--legacy-db', default=DEFAULT_LEGACY_DB)
    parser.add_argument('--source', default='all')
    parser.add_argument('--batch-size', type=int, default=1000)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--state-file', type=Path, default=DEFAULT_STATE_FILE)
    parser.add_argument('--reset-state', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--no-vectors', action='store_true')
    parser.add_argument('--log-level', default='INFO')
    parser.add_argument('--target-host')
    parser.add_argument('--target-port')
    parser.add_argument('--target-user')
    parser.add_argument('--target-db')
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format='%(asctime)s %(levelname)s %(message)s',
    )
    if args.batch_size <= 0:
        raise ValueError('--batch-size must be positive')

    if args.reset_state and args.state_file.exists():
        args.state_file.unlink()
    state = load_state(args.state_file)
    state['_path'] = str(args.state_file)
    include_vectors = not args.no_vectors
    sources = parse_sources(args.source)

    conninfo = build_target_conninfo(
        host_override=args.target_host,
        port_override=args.target_port,
        user_override=args.target_user,
        db_override=args.target_db,
    )

    with psycopg.connect(conninfo, row_factory=dict_row) as conn:
        if 'validate' in sources:
            run_validation(args.legacy_host, args.legacy_db, conn)
            sources = [source for source in sources if source != 'validate']
        journal_cache: dict[str, Optional[str]] = {}
        all_stats: list[SourceStats] = []
        for source in sources:
            LOGGER.info('Starting source %s', source)
            if source == 'arxiv-orgs':
                stats = process_legacy_pages(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    source=source,
                    select_builder=lambda cursor, page_limit: (
                        arxiv_org_select_sql(int(cursor), page_limit)
                    ),
                    normalizer=normalize_arxiv_org_row,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                    default_state=0,
                    state_getter=lambda row: int(row['source_id']),
                    writer=write_arxiv_orgs,
                )
            elif source == 'pubmed-journals':
                def normalize(row: dict[str, Any]) -> Optional[dict[str, Any]]:
                    return normalize_journal_row(row, conn, journal_cache)

                stats = process_legacy_pages(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    source=source,
                    select_builder=lambda cursor, page_limit: (
                        pubmed_journal_select_sql(int(cursor), page_limit)
                    ),
                    normalizer=normalize,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                    default_state=0,
                    state_getter=lambda row: int(row['source_id']),
                    writer=write_pubmed_journals,
                )
            elif source == 'arxiv':
                stats = process_legacy_pages(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    source=source,
                    select_builder=lambda cursor, page_limit: arxiv_select_sql(
                        last_id=int(cursor),
                        limit=page_limit,
                        include_vectors=include_vectors,
                    ),
                    normalizer=normalize_arxiv_row,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                    default_state=0,
                    state_getter=lambda row: int(row['source_id']),
                    writer=write_arxiv,
                )
            elif source == 'arxiv-missing':
                stats = process_arxiv_missing(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                )
            elif source == 'arxiv-vectors':
                stats = process_arxiv_vector_holes(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                )
            elif source == 'pubmed-articles':
                def writer(
                    writer_conn: psycopg.Connection,
                    writer_rows: Sequence[dict[str, Any]],
                    writer_stats: SourceStats,
                ) -> None:
                    write_pubmed_articles(
                        writer_conn,
                        writer_rows,
                        writer_stats,
                        journal_cache,
                    )

                stats = process_legacy_pages(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    source=source,
                    select_builder=lambda cursor, page_limit: (
                        pubmed_article_select_sql(
                            last_id=int(cursor),
                            limit=page_limit,
                            include_vectors=include_vectors,
                        )
                    ),
                    normalizer=normalize_pubmed_row,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                    default_state=0,
                    state_getter=lambda row: int(row['source_id']),
                    writer=writer,
                )
            elif source == 'pubmed-tail':
                stats = process_pubmed_tail(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                    journal_cache=journal_cache,
                    include_vectors=include_vectors,
                )
            elif source == 'pubmed-missing':
                stats = process_pubmed_missing(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                    journal_cache=journal_cache,
                )
            elif source == 'pubmed-needed':
                stats = process_pubmed_needed(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                    journal_cache=journal_cache,
                )
            elif source == 'pubmed-vectors':
                stats = process_pubmed_vector_holes(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                )
            elif source == 'pubmed-citations':
                def citation_select(cursor: Any, page_limit: int) -> str:
                    cursor_dict = cursor or {'article_id': 0, 'ref_idx': 0}
                    return pubmed_citation_select_sql(
                        last_article_id=int(cursor_dict.get('article_id', 0)),
                        last_ref_idx=int(cursor_dict.get('ref_idx', 0)),
                        limit=page_limit,
                    )

                stats = process_legacy_pages(
                    conn=conn,
                    host=args.legacy_host,
                    db=args.legacy_db,
                    source=source,
                    select_builder=citation_select,
                    normalizer=normalize_pubmed_citation_row,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                    state=state,
                    state_key=source,
                    default_state={'article_id': 0, 'ref_idx': 0},
                    state_getter=lambda row: {
                        'article_id': int(row['source_article_id']),
                        'ref_idx': int(row['source_ref_idx']),
                    },
                    writer=write_pubmed_citations,
                )
            else:  # pragma: no cover - guarded by parse_sources
                raise ValueError(f'Unsupported source: {source}')
            all_stats.append(stats)
            LOGGER.info('Finished source %s: %s', source, stats.as_dict())
    print(json.dumps([stats.as_dict() for stats in all_stats], indent=2))


if __name__ == '__main__':
    main()
