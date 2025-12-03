import asyncio
import json
import os
import re
import xml.etree.ElementTree as ET

from .db import SUB_QUERY_COUNT, escape_bm25_query_simple, execute_query
from .models import ocr_and_pack, check_markdown_cache
from datetime import date, datetime
from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, ConfigDict
from typing import Optional, Union, List

from .shared import (
    MAX_RESULTS,  MAX_DISTANCE, MAX_SCORE, unaccent, url_exists,
    download, parse_identifier, get_public_base_url, refine_query,
    perform_embedding_search as _perform_embedding_search,
    perform_bm25_search as _perform_bm25_search,
    rerank, pack_resp_for_agent, query_cache, upsert_cache,
)

ARXIV_TABLE_NAME = "ts_arxiv"
ARXIV_ABSTRACT_EMBED_TABLE_NAME = "ts_arxiv_embed_abstract_srv"
ARXIV_SECTION_TABLE_NAME = "ts_arxiv_sections"
ARXIV_SECTION_EMBED_TABLE_NAME = "ts_arxiv_embed_section_text_srv"
GCS_ARXIV_BUCKET = 'arxiv-dataset'
DEFAULT_DATE_RANGE_START = 0
DEFAULT_DATE_RANGE_END = 999999
MAX_CITATION_COUNT = 50
SCORING_YEAR_RANGE = 5
MAX_RERANK_INPUT_LEN = 50
MAX_SUBQUERY_COUNT = 3
MIN_DATE_RANGE = 0
MAX_DATE_RANGE = 999999
TITLE_BM25_WEIGHT = 0.2
ABSTRACT_BM25_WEIGHT = 0.1
INTRODUCTION_BM25_WEIGHT = 0.1
ABSTRACT_VECTOR_WEIGHT = 0.2
INTRODUCTION_VECTOR_WEIGHT = 0.2
REFERENCE_WEIGHT = 0.1
DATE_WEIGHT = 0.1
DEFAULT_RESULTS = 10
RERANK_FACTOR = 1.3


def template_filter(
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    str_sql, values = ["ts_arxiv.ready = TRUE"], []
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


def template_vector_search_ts_arxiv_abstract(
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
    sql = f"""SELECT {table_name}.id,
        ({table_name}.vector <-> %s::vector) as abstract_vector_distance,
        (1 / (1 + ({table_name}.vector <-> %s::vector))) as abstract_vector_similarity
        FROM {table_name}, ts_arxiv WHERE {table_name}.id = ts_arxiv.id
        AND {filter_sql}
        ORDER BY abstract_vector_distance ASC OFFSET %s LIMIT %s"""
    values = (e, e, *filter_values, 0, SUB_QUERY_COUNT)
    return sql, values


def template_vector_search_ts_arxiv_introduction(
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
    sql = f"""SELECT {table_name}.id,
        ({table_name}.introduction_vector <-> %s::vector) as introduction_vector_distance,
        (1 / (1 + ({table_name}.introduction_vector <-> %s::vector))) as introduction_vector_similarity
        FROM {table_name}, ts_arxiv WHERE {table_name}.id = ts_arxiv.id
        AND {filter_sql}
        ORDER BY introduction_vector_distance ASC OFFSET %s LIMIT %s"""
    values = (e, e, *filter_values, 0, SUB_QUERY_COUNT)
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
    if not b:
        # special case for empty topic with filter
        sql = f"""SELECT id, 0 as title_bm25_score FROM {table_name}
            WHERE {filter_sql} ORDER BY id DESC OFFSET %s LIMIT %s"""
        values = (*filter_values, 0, SUB_QUERY_COUNT)
        return sql, values
    weights = {}
    if title_bm25_weight:
        weights['title'] = title_bm25_weight + 1
    if abstract_bm25_weight:
        weights['abstract'] = abstract_bm25_weight + 1
    bs = []
    for k, r in weights.items():
        for i in range(len(b)):
            bs.append(
                f'{k}:"{escape_bm25_query_simple(b[i])}"^'
                + str(int((1 + (len(b) - 1 - i) / 10) * r * 100) / 100)
            )
    sql = f"""WITH cand AS (SELECT id FROM {table_name} WHERE {filter_sql})
        SELECT {table_name}.id,
        paradedb.score({table_name}.id) AS title_bm25_score
        FROM {table_name} JOIN cand USING (id)
        WHERE {table_name}.title @@@ %s
        ORDER BY title_bm25_score DESC OFFSET %s LIMIT %s"""
    values = (*filter_values, ' '.join(bs), 0, SUB_QUERY_COUNT)
    return sql, values


def template_bm25_search_ts_arxiv_abstract(
    table_name: str, b: any,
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
    c, zb = len(b) - 1, zip(b, range(len(b)))
    b = [f'"{escape_bm25_query_simple(b)}"^1.{c-i}' for b, i in zb]
    sql = f"""WITH cand AS (SELECT id FROM {table_name} WHERE {filter_sql})
        SELECT {table_name}.id,
        paradedb.score({table_name}.id) as abstract_bm25_score
        FROM {table_name} JOIN cand USING (id)
        WHERE {table_name}.abstract @@@ %s
        ORDER BY abstract_bm25_score DESC OFFSET %s LIMIT %s"""
    values = (*filter_values, ' '.join(b), 0, SUB_QUERY_COUNT)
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
    c, zb = len(b) - 1, zip(b, range(len(b)))
    b = [
        f'"{escape_bm25_query_simple(b)}"^'
        + str(int((1 + (c - i) / 10) * introduction_bm25_weight * 100) / 100)
        for b, i in zb
    ]
    sql = f"""WITH cand AS (SELECT id FROM ts_arxiv WHERE {filter_sql})
        SELECT {table_name}.id, paradedb.score({table_name}.id) as introduction_bm25_score
        FROM {table_name} JOIN cand USING (id)
        WHERE {table_name}.introduction_text @@@ %s
        ORDER BY introduction_bm25_score DESC OFFSET %s LIMIT %s"""
    values = (*filter_values, ' '.join(b), 0, SUB_QUERY_COUNT)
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
        ts_arxiv_sections.introduction_text as introduction,
        ts_arxiv.orgs_ror, ts_arxiv.orgs_nk,
        ts_arxiv.hash
        FROM ts_arxiv LEFT JOIN ts_arxiv_sections
        ON ts_arxiv.id = ts_arxiv_sections.id
        WHERE ts_arxiv.{id_type} IN ('{"','".join([assert_id(id) for id in ids])}')
        """
    return sql, ()


def get_arxiv_knowledge_cutoff_date() -> Optional[str]:
    """Return the latest publication month available in ts_arxiv as a YYYY-MM string."""
    sql = "SELECT MAX(pub_date_year_month) AS cutoff FROM ts_arxiv"
    result = execute_query(sql, ())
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
    date_weight=DATE_WEIGHT
):
    title_bm25_score = result['title_bm25_score'] if result.get(
        'title_bm25_score') is not None else 0
    abstract_bm25_score = result['abstract_bm25_score'] if result.get(
        'abstract_bm25_score') is not None else 0
    introduction_bm25_score = result['introduction_bm25_score'] if result.get(
        'introduction_bm25_score') is not None else 0
    abstract_vector_distance = result['abstract_vector_distance'] if result.get(
        'abstract_vector_distance') is not None else MAX_DISTANCE
    introduction_vector_distance = result['introduction_vector_distance'] if result.get(
        'introduction_vector_distance') is not None else MAX_DISTANCE
    normalized_title_bm25_score = title_bm25_score / MAX_SCORE
    normalized_abstract_bm25_score = abstract_bm25_score / MAX_SCORE
    normalized_introduction_bm25_score = introduction_bm25_score / MAX_SCORE
    normalized_abstract_vector_distance = 1 - \
        (abstract_vector_distance / MAX_DISTANCE)
    normalized_introduction_vector_distance = 1 - \
        (introduction_vector_distance / MAX_DISTANCE)
    fusion_score = title_bm25_weight * normalized_title_bm25_score \
        + abstract_bm25_weight * normalized_abstract_bm25_score \
        + introduction_bm25_weight * normalized_introduction_bm25_score \
        + abstract_vector_weight * normalized_abstract_vector_distance \
        + introduction_vector_weight * normalized_introduction_vector_distance \
        + reference_weight * result['citation_score'] \
        + date_weight * result['date_score']
    return fusion_score


def query_orgs(ror_ids: list[str], nk_ids: list[str]) -> list:
    sql = f"""SELECT * FROM ts_arxiv_orgs
        WHERE rorid IN ('{"','".join(ror_ids)}')
        OR nkid IN ('{"','".join(nk_ids)}')"""
    return execute_query(sql, ())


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
    res = execute_query(sql, values)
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
    orgs = query_orgs(list(org_ror_ids), list(org_nk_ids))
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
        cached_result = query_cache(query_cache_key, pack_arxiv_meta)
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

    tasks_to_run = []
    search_filter_args = {
        "categories": config.categories,
        "organizations": config.organizations,
        "date_range_start": config.date_range_start,
        "date_range_end": config.date_range_end
    }

    if (config.title_bm25_weight > 0 or config.abstract_bm25_weight > 0) \
            and tp_resp['keywords'] or \
            (not tp_resp['keywords'] and not tp_resp['sentences']):
        # fixed topic for empty topic query
        search_topic = tp_resp if tp_resp['keywords'] else {"keywords": ['']}
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            search_topic, template_bm25_search_ts_arxiv_title_abstract,
            ARXIV_TABLE_NAME, ext_args={
                **search_filter_args,
                "title_bm25_weight": config.title_bm25_weight,
                "abstract_bm25_weight": config.abstract_bm25_weight,
            }
        )))
    # if config.abstract_bm25_weight > 0 and tp_resp['keywords']:
    #     tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
    #         tp_resp, template_bm25_search_ts_arxiv_abstract,
    #         ARXIV_TABLE_NAME, ext_args=search_filter_args
    #     )))
    if config.introduction_bm25_weight > 0 and tp_resp['keywords']:
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, template_bm25_search_ts_arxiv_introduction,
            ARXIV_SECTION_TABLE_NAME, ext_args=search_filter_args
        )))
    if config.abstract_vector_weight > 0 and tp_resp['sentences']:
        tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
            tp_resp, template_vector_search_ts_arxiv_abstract,
            ARXIV_ABSTRACT_EMBED_TABLE_NAME, ext_args=search_filter_args
        )))
    if config.introduction_vector_weight > 0 and tp_resp['sentences']:
        tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
            tp_resp, template_vector_search_ts_arxiv_introduction,
            ARXIV_SECTION_EMBED_TABLE_NAME, ext_args=search_filter_args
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
            'title_bm25_score': 0,
            'abstract_bm25_score': 0,
            'introduction_bm25_score': 0,
            'abstract_vector_distance': MAX_DISTANCE,
            'abstract_vector_similarity': 0,
            'introduction_vector_distance': MAX_DISTANCE,
            'introduction_vector_similarity': 0,
            **row,
        }
        if id not in merged_text_results:
            merged_text_results[id] = row
        else:
            merged_text_results[id] = {
                **row,
                'title_bm25_score': min(MAX_SCORE, max(
                    merged_text_results[id]['title_bm25_score'],
                    row['title_bm25_score']
                )),
                'abstract_bm25_score': min(MAX_SCORE, max(
                    merged_text_results[id]['abstract_bm25_score'],
                    row['abstract_bm25_score']
                )),
                'introduction_bm25_score': min(MAX_SCORE, max(
                    merged_text_results[id]['introduction_bm25_score'],
                    row['introduction_bm25_score']
                )),
                'abstract_vector_distance': min(
                    merged_text_results[id]['abstract_vector_distance'],
                    row['abstract_vector_distance']
                ),
                'abstract_vector_similarity': max(
                    merged_text_results[id]['abstract_vector_similarity'],
                    row['abstract_vector_similarity']
                ),
                'introduction_vector_distance': min(
                    merged_text_results[id]['introduction_vector_distance'],
                    row['introduction_vector_distance']
                ),
                'introduction_vector_similarity': max(
                    merged_text_results[id]['introduction_vector_similarity'],
                    row['introduction_vector_similarity']
                ),
            }

    if merged_text_results.values():
        print("> Get sorting meta...")
        sql, values = template_get_sorting_meta(
            [row['id'] for row in merged_text_results.values()]
        )
        filtered_res = execute_query(sql, values)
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
                row['abstract_vector_distance'],
                row['introduction_vector_distance']
            ))
            bm25_score = pack_max_score((
                row['title_bm25_score'],
                row['abstract_bm25_score'],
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
        upsert_cache(query_cache_key, m_res_final, debug=debug)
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
    identifier: str, force_fetch: bool = False
) -> tuple[Optional[str], Optional[str]]:
    meta = await get_arxiv_paper_info_by_id(identifier)
    if not meta:
        return None, None
    # Check GCS cache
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
    - abstract_vector_weight: Float, weight for abstract vector scoring (default: 0.2, maximum is 1, use 0 to disable this source).
    - introduction_vector_weight: Float, weight for introduction vector scoring (default: 0.2, maximum is 1, use 0 to disable this source).
    - reference_weight: Float, weight for citation count scoring, higher citation count has higher score (default: 0.1, maximum is 1).
    - date_weight: Float, weight for publication date scoring, latest papers have higher score (default: 0.1, maximum is 1).
    - categories: List, items is string, categories to filter, e.g. ["cs.AI", "cs.LG"] (default is `null` means no category filter).
    - organizations: List, items is string, organizations to filter, e.g. ["NVIDIA", "Google"] (default is `null` means no organization filter).
    - date_range_start: The start year and month (in format YYYYMM) to filter the results, default is `null` means no filter, default is no filter.
    - date_range_end: The end year and month (in format YYYYMM) to filter the results, default is `null` means no filter, default is no filter.

Tip:
    - You DO NOT need to use all the index sources (title_bm25_weight, abstract_bm25_weight, introduction_bm25_weight, abstract_vector_weight, introduction_vector_weight), you can use some of them or all of them. Try your best to help users with information extraction.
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


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    # asyncio.run(query_arxiv_tool("CUDA", organizations=["NVIDIA"]))
    asyncio.run(get_arxiv_markdown_content(
        'arxiv:hash:19f6f9b02834a78c8ef0af5422105d9fc8ae0e9b0bc45d5fdf3a6729ee1aca41'))


__all__ = [
    "ARXIV_TABLE_NAME",
    "ARXIV_ABSTRACT_EMBED_TABLE_NAME",
    "ARXIV_SECTION_TABLE_NAME",
    "ARXIV_SECTION_EMBED_TABLE_NAME",
    "DEFAULT_DATE_RANGE_START",
    "DEFAULT_DATE_RANGE_END",
    "MAX_CITATION_COUNT",
    "SCORING_YEAR_RANGE",
    "MAX_RERANK_INPUT_LEN",
    "MAX_SUBQUERY_COUNT",
    "MIN_DATE_RANGE",
    "MAX_DATE_RANGE",
    "TITLE_BM25_WEIGHT",
    "ABSTRACT_BM25_WEIGHT",
    "ABSTRACT_VECTOR_WEIGHT",
    "INTRODUCTION_BM25_WEIGHT",
    "INTRODUCTION_VECTOR_WEIGHT",
    "REFERENCE_WEIGHT",
    "DATE_WEIGHT",
    "query_arxiv",
    "QueryConfigurationArxiv",
    "get_arxiv_paper_info_by_id",
    "get_arxiv_source_meta_by_id",
    "fetch_arxiv_markdown_by_paper_id_or_hash_for_view",
    "expand_markdown_placeholders",
    "get_arxiv_knowledge_cutoff_date",
]
