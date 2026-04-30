from datetime import datetime

from lib.arxiv import (
    ArxivRecord,
    build_record_payload,
    format_organizations,
    normalize_categories_flat,
)
from lib.medpub import (
    PUBMED_ARTICLE_SQL_COLUMNS,
    build_ts_pubmed_article_insert_values,
)


def test_arxiv_normalize_categories_flat_matches_search_shape() -> None:
    categories = ['cs.LG cs.AI', 'cs.SI', 'cs.AI', '']
    assert normalize_categories_flat(categories) == [
        'cs.AI',
        'cs.LG',
        'cs.SI',
    ]


def test_arxiv_build_record_payload_includes_categories_flat() -> None:
    record = ArxivRecord(
        paper_id='2501.01234',
        title='Example',
        abstract='Abstract',
        authors=['Alice'],
        comments='',
        journal_ref='',
        doi='',
        report_no='',
        categories=['cs.LG cs.AI', 'cs.SI'],
        license='',
        created=datetime(2025, 1, 1),
        updated=datetime(2025, 1, 2),
        versions=['v1'],
    )
    payload = build_record_payload(record)
    assert payload['categories_flat'] == ['cs.AI', 'cs.LG', 'cs.SI']
    assert payload['categories'] == ['cs.LG cs.AI', 'cs.SI']


def test_arxiv_format_organizations_filters_company_noise() -> None:
    names = [
        'Berg (United States)',
        'Northwestern University',
        'Northwestern University',
        'University of North Carolina at Chapel Hill',
        'SAS Institute, Inc.',
    ]
    assert format_organizations(names) == (
        'northwestern university '
        'university of north carolina at chapel hill'
    )


def test_pubmed_article_insert_values_include_doi() -> None:
    payload = {
        'pmcid': 'PMC1',
        'pmid': '1',
        'doi': '10.1000/example',
        'title': 'Title',
        'isbn': None,
        'dates_json': {},
        'subjects_json': [],
        'keywords': ['alpha'],
        'funding_statements': None,
        'funders_json': [],
        'license_text': None,
        'license_href': None,
        'license_type': None,
        'copyright_statement': None,
        'copyright_year': None,
        'holder': None,
        'permissions_extras': {},
        'stored_files_json': [],
        'self_uris_json': [],
        'supplementary_json': [],
    }
    values = build_ts_pubmed_article_insert_values(payload, journal_id=42)
    assert PUBMED_ARTICLE_SQL_COLUMNS[2] == 'doi'
    assert values[2] == '10.1000/example'
    assert len(values) == len(PUBMED_ARTICLE_SQL_COLUMNS)
