import os
from dataclasses import dataclass
from datetime import date, datetime
from math import ceil
from typing import Callable, Iterable, Sequence
from urllib.parse import quote, urlsplit

from fastapi import HTTPException, Request

from lib.db import execute_query
from lib.db import table_name
from lib.env import get_api_public_root

SITEMAP_NS = 'http://www.sitemaps.org/schemas/sitemap/0.9'
MAX_URLS_PER_SITEMAP = 1000
ARXIV_TABLE = table_name('data_arxiv')
PUBMED_TABLE = table_name('data_pubmed')
POLICY_CA_TABLE = table_name('data_policy_ca')
POLICY_TX_TABLE = table_name('data_policy_tx')
POLICY_WA_TABLE = table_name('data_policy_wa')


async def _run_query(sql: str, values: list) -> list[dict]:
    return await execute_query(sql, values)


def _format_lastmod(value: datetime | date | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    return value.isoformat()


def _is_newer(
    candidate: datetime | date | None,
    current: datetime | date | None,
) -> bool:
    if candidate is None:
        return False
    if current is None:
        return True
    return candidate > current


@dataclass(frozen=True)
class SitemapBucket:
    value: int
    lastmod: datetime | date | None


@dataclass(frozen=True)
class SitemapLocation:
    loc: str
    lastmod: datetime | date | None = None


@dataclass(frozen=True)
class SitemapUrlEntry:
    loc: str
    lastmod: datetime | date | None = None


@dataclass(frozen=True)
class SitemapValue:
    value: str
    lastmod: datetime | date | None


@dataclass(frozen=True)
class SitemapDataset:
    key: str
    table: str
    id_column: str
    id_text_expression: str
    order_expression: str
    publish_date_column: str
    lastmod_expression: str
    url_builder: Callable[[Request, str, str], list[str]]


def _dataset_base_where(dataset: SitemapDataset) -> str:
    return (
        f'{dataset.publish_date_column} IS NOT NULL '
        f'AND {dataset.publish_date_column} > 0'
    )


def _validate_year(year: int) -> None:
    if year < 1000 or year > 9999:
        raise HTTPException(status_code=400, detail='Invalid sitemap year.')


def _validate_month(month: int) -> None:
    if month < 0 or month > 12:
        raise HTTPException(status_code=400, detail='Invalid sitemap month.')


def _validate_day(day: int) -> None:
    if day < 0 or day > 31:
        raise HTTPException(status_code=400, detail='Invalid sitemap day.')


def _year_bounds(dataset: SitemapDataset, year: int) -> tuple[int, int]:
    return year * 10000, year * 10000 + 1299


def _month_bounds(
    dataset: SitemapDataset,
    year: int,
    month: int,
) -> tuple[int, int]:
    lower = year * 10000 + month * 100
    return lower, lower + 99


def _day_bounds(
    dataset: SitemapDataset,
    year: int,
    month: int,
    day: int,
) -> tuple[int, int]:
    del dataset
    value = year * 10000 + month * 100 + day
    return value, value


def _split_publish_date(
    dataset: SitemapDataset,
    value: int,
) -> tuple[int, int, int]:
    del dataset
    return value // 10000, (value // 100) % 100, value % 100


def _descending_range(start: int, end: int) -> list[int]:
    if end < start:
        return []
    return list(range(end, start - 1, -1))


async def dataset_publish_date_span(
    dataset: SitemapDataset,
    lower: int | None = None,
    upper: int | None = None,
) -> tuple[int, int] | None:
    values: list[int] = []
    sql = (
        f'SELECT MIN({dataset.publish_date_column}) AS min_value, '
        f'MAX({dataset.publish_date_column}) AS max_value '
        f'FROM {dataset.table} '
        f'WHERE {_dataset_base_where(dataset)} '
    )
    if lower is not None and upper is not None:
        sql += f'AND {dataset.publish_date_column} BETWEEN %s AND %s'
        values.extend([lower, upper])
    rows = await _run_query(sql, values)
    if not rows:
        return None
    min_value = rows[0].get('min_value')
    max_value = rows[0].get('max_value')
    if min_value is None or max_value is None:
        return None
    return int(min_value), int(max_value)


async def dataset_year_entries(dataset: SitemapDataset) -> list[SitemapBucket]:
    span = await dataset_publish_date_span(dataset)
    if span is None:
        return []
    min_value, max_value = span
    min_year, _, _ = _split_publish_date(dataset, min_value)
    max_year, _, _ = _split_publish_date(dataset, max_value)
    return [
        SitemapBucket(value=year, lastmod=None)
        for year in _descending_range(min_year, max_year)
    ]


async def dataset_month_entries(
    dataset: SitemapDataset,
    year: int,
) -> list[SitemapBucket]:
    _validate_year(year)
    lower, upper = _year_bounds(dataset, year)
    span = await dataset_publish_date_span(dataset, lower, upper)
    if span is None:
        return []
    min_value, max_value = span
    _, min_month, _ = _split_publish_date(dataset, min_value)
    _, max_month, _ = _split_publish_date(dataset, max_value)
    return [
        SitemapBucket(value=month, lastmod=None)
        for month in _descending_range(min_month, max_month)
    ]


async def dataset_day_entries(
    dataset: SitemapDataset,
    year: int,
    month: int,
) -> list[SitemapBucket]:
    _validate_year(year)
    _validate_month(month)
    lower, upper = _month_bounds(dataset, year, month)
    span = await dataset_publish_date_span(dataset, lower, upper)
    if span is None:
        return []
    min_value, max_value = span
    _, _, min_day = _split_publish_date(dataset, min_value)
    _, _, max_day = _split_publish_date(dataset, max_value)
    return [
        SitemapBucket(value=day, lastmod=None)
        for day in _descending_range(min_day, max_day)
    ]


async def dataset_day_page_count(
    dataset: SitemapDataset,
    year: int,
    month: int,
    day: int,
) -> int:
    _validate_year(year)
    _validate_month(month)
    _validate_day(day)
    bounds = _day_bounds(dataset, year, month, day)
    lower, upper = bounds
    sql = (
        'SELECT COUNT(*) AS doc_count '
        f'FROM {dataset.table} '
        f'WHERE {_dataset_base_where(dataset)} '
        f'AND {dataset.publish_date_column} BETWEEN %s AND %s'
    )
    rows = await _run_query(sql, [lower, upper])
    if not rows:
        return 0
    return int(rows[0].get('doc_count') or 0)


async def dataset_page_values(
    dataset: SitemapDataset,
    year: int,
    month: int,
    day: int,
    page: int,
) -> list[SitemapValue]:
    if page < 1:
        raise HTTPException(status_code=400, detail='Invalid sitemap page.')
    _validate_year(year)
    _validate_month(month)
    _validate_day(day)
    bounds = _day_bounds(dataset, year, month, day)
    lower, upper = bounds
    offset = (page - 1) * MAX_URLS_PER_SITEMAP
    sql = (
        f'SELECT {dataset.id_text_expression} AS value, '
        f'{dataset.lastmod_expression} AS lastmod '
        f'FROM {dataset.table} '
        f'WHERE {_dataset_base_where(dataset)} '
        f'AND {dataset.publish_date_column} BETWEEN %s AND %s '
        f'ORDER BY {dataset.order_expression} '
        'LIMIT %s OFFSET %s'
    )
    rows = await _run_query(
        sql,
        [lower, upper, MAX_URLS_PER_SITEMAP, offset],
    )
    return [
        SitemapValue(value=str(row['value']), lastmod=row.get('lastmod'))
        for row in rows
        if row.get('value')
    ]


def _deduplicate_urls(urls: Sequence[SitemapUrlEntry]) -> list[SitemapUrlEntry]:
    dedup: dict[str, SitemapUrlEntry] = {}
    for entry in urls:
        existing = dedup.get(entry.loc)
        if _is_newer(entry.lastmod, existing.lastmod if existing else None):
            dedup[entry.loc] = entry
        elif entry.loc not in dedup:
            dedup[entry.loc] = entry
    return list(dedup.values())


def build_sitemap_index(locations: Iterable[SitemapLocation | str]) -> bytes:
    import xml.etree.ElementTree as ET

    root = ET.Element('sitemapindex', xmlns=SITEMAP_NS)
    for loc in locations:
        if isinstance(loc, SitemapLocation):
            location = loc.loc
            lastmod_value = loc.lastmod
        else:
            location = loc
            lastmod_value = None
        sitemap_el = ET.SubElement(root, 'sitemap')
        loc_el = ET.SubElement(sitemap_el, 'loc')
        loc_el.text = location
        if lastmod_value:
            lastmod_el = ET.SubElement(sitemap_el, 'lastmod')
            formatted = _format_lastmod(lastmod_value)
            if formatted:
                lastmod_el.text = formatted
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def build_urlset(urls: Iterable[SitemapUrlEntry | str]) -> bytes:
    import xml.etree.ElementTree as ET

    if not isinstance(urls, Sequence):
        urls = list(urls)

    entries: list[SitemapUrlEntry] = []
    for loc in urls:
        if isinstance(loc, SitemapUrlEntry):
            entries.append(loc)
        else:
            entries.append(SitemapUrlEntry(loc=loc))

    deduped_entries = _deduplicate_urls(entries)

    root = ET.Element('urlset', xmlns=SITEMAP_NS)
    for entry in deduped_entries:
        url_el = ET.SubElement(root, 'url')
        loc_el = ET.SubElement(url_el, 'loc')
        loc_el.text = entry.loc
        if entry.lastmod:
            lastmod_el = ET.SubElement(url_el, 'lastmod')
            formatted = _format_lastmod(entry.lastmod)
            if formatted:
                lastmod_el.text = formatted
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def get_base_url(request: Request) -> str:
    base = os.getenv('API_PUBLIC_ROOT', '').strip()
    if base:
        return get_api_public_root()
    return f'{request.url.scheme}://{request.url.netloc}'


def apply_base_url(request: Request, absolute_url: str) -> str:
    base = get_base_url(request)
    parsed = urlsplit(absolute_url)
    path = parsed.path or '/'
    query = f'?{parsed.query}' if parsed.query else ''
    return f'{base}{path}{query}'


def arxiv_document_url_builder(
    request: Request,
    source: str,
    value: str,
) -> list[str]:
    del source
    base = get_base_url(request)
    return [f'{base}/documents/arXiv:{quote(value, safe="")}']


def pubmed_document_url_builder(
    request: Request,
    source: str,
    value: str,
) -> list[str]:
    del source
    base = get_base_url(request)
    return [f'{base}/documents/PMCID:PMC{quote(value, safe="")}']


def policy_document_url_builder(
    request: Request,
    source: str,
    value: str,
) -> list[str]:
    jurisdiction_codes = {
        'policy_ca': 'US-CA',
        'policy_tx': 'US-TX',
        'policy_wa': 'US-WA',
    }
    jurisdiction_code = jurisdiction_codes[source]
    base = get_base_url(request)
    return [f'{base}/documents/Policy:{jurisdiction_code}:{value}']


DATASETS: dict[str, SitemapDataset] = {
    'arxiv': SitemapDataset(
        key='arxiv',
        table=ARXIV_TABLE,
        id_column=f'{ARXIV_TABLE}.id',
        id_text_expression=f'{ARXIV_TABLE}.id::text',
        order_expression=f'{ARXIV_TABLE}.id::text',
        publish_date_column=f'{ARXIV_TABLE}.publish_date',
        lastmod_expression=f'{ARXIV_TABLE}.updated_at',
        url_builder=arxiv_document_url_builder,
    ),
    'pubmed': SitemapDataset(
        key='pubmed',
        table=PUBMED_TABLE,
        id_column=f'{PUBMED_TABLE}.pmcid',
        id_text_expression=f'{PUBMED_TABLE}.pmcid::text',
        order_expression=f'{PUBMED_TABLE}.pmcid',
        publish_date_column=f'{PUBMED_TABLE}.publish_date',
        lastmod_expression=f'{PUBMED_TABLE}.updated_at',
        url_builder=pubmed_document_url_builder,
    ),
    'policy_ca': SitemapDataset(
        key='policy_ca',
        table=POLICY_CA_TABLE,
        id_column=f'{POLICY_CA_TABLE}.id',
        id_text_expression=f'{POLICY_CA_TABLE}.id::text',
        order_expression=f'{POLICY_CA_TABLE}.id',
        publish_date_column=f'{POLICY_CA_TABLE}.publish_date',
        lastmod_expression=f'{POLICY_CA_TABLE}.extracted_at',
        url_builder=policy_document_url_builder,
    ),
    'policy_tx': SitemapDataset(
        key='policy_tx',
        table=POLICY_TX_TABLE,
        id_column=f'{POLICY_TX_TABLE}.id',
        id_text_expression=f'{POLICY_TX_TABLE}.id::text',
        order_expression=f'{POLICY_TX_TABLE}.id',
        publish_date_column=f'{POLICY_TX_TABLE}.publish_date',
        lastmod_expression=f'{POLICY_TX_TABLE}.extracted_at',
        url_builder=policy_document_url_builder,
    ),
    'policy_wa': SitemapDataset(
        key='policy_wa',
        table=POLICY_WA_TABLE,
        id_column=f'{POLICY_WA_TABLE}.id',
        id_text_expression=f'{POLICY_WA_TABLE}.id::text',
        order_expression=f'{POLICY_WA_TABLE}.id',
        publish_date_column=f'{POLICY_WA_TABLE}.publish_date',
        lastmod_expression=f'{POLICY_WA_TABLE}.extracted_at',
        url_builder=policy_document_url_builder,
    ),
}


def get_dataset(dataset_key: str) -> SitemapDataset:
    dataset = DATASETS.get(dataset_key)
    if not dataset:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown sitemap dataset '{dataset_key}'.",
        )
    return dataset


def format_bucket(value: int) -> str:
    return f'{value:02d}'


def page_count_to_total_pages(doc_count: int) -> int:
    if doc_count <= 0:
        return 0
    return ceil(doc_count / MAX_URLS_PER_SITEMAP)


__all__ = [
    'DATASETS',
    'MAX_URLS_PER_SITEMAP',
    'SitemapBucket',
    'SitemapDataset',
    'SitemapLocation',
    'SitemapUrlEntry',
    'SitemapValue',
    'apply_base_url',
    'build_sitemap_index',
    'build_urlset',
    'dataset_day_entries',
    'dataset_day_page_count',
    'dataset_month_entries',
    'dataset_page_values',
    'dataset_publish_date_span',
    'dataset_year_entries',
    'format_bucket',
    'get_base_url',
    'get_dataset',
    'page_count_to_total_pages',
]
