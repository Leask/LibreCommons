from datetime import datetime

from lib.arxiv import (
    ArxivRecord,
    assert_categories,
    build_record_payload,
    normalize_categories,
    normalize_version,
    normalize_versions,
)
from lib.db import normalize_row_data
from lib.pubmed import PubMedRecord, build_article_payload


def test_arxiv_normalize_categories_matches_search_shape() -> None:
    categories = ['cs.LG cs.AI', 'cs.SI', 'cs.AI', 'cs.ai', '']
    assert normalize_categories(categories) == [
        'cs.AI',
        'cs.LG',
        'cs.SI',
    ]


def test_arxiv_build_record_payload_normalizes_categories() -> None:
    record = ArxivRecord(
        paper_id='2501.01234',
        submitter='Alice Submitter',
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
        version=2,
    )
    payload = build_record_payload(record)
    assert 'categories_flat' not in payload
    assert 'created_at' not in payload
    assert 'updated_at' not in payload
    assert 'hash' not in payload
    assert 'paper_id' not in payload
    assert 'url' not in payload
    assert payload['id'] == '2501.01234'
    assert payload['submitter'] == 'Alice Submitter'
    assert payload['categories'] == ['cs.AI', 'cs.LG', 'cs.SI']
    assert payload['version'] == 2
    assert payload['stage'] == 0


def test_arxiv_normalize_version_matches_storage_shape() -> None:
    assert normalize_version(['v2', '1', 'v10', 'bad', 'v2']) == 10


def test_arxiv_normalize_versions_matches_api_shape() -> None:
    assert normalize_versions(['v2', '1', 'v10', 'bad', 'v2']) == [
        'v1',
        'v2',
        'v3',
        'v4',
        'v5',
        'v6',
        'v7',
        'v8',
        'v9',
        'v10',
    ]


def test_arxiv_assert_categories_accepts_legacy_category_ids() -> None:
    assert assert_categories([
        'cs.AI',
        'hep-th',
        'math-ph',
        'cond-mat.mtrl-sci',
        'not a category',
    ]) == [
        'cs.AI',
        'hep-th',
        'math-ph',
        'cond-mat.mtrl-sci',
    ]


def test_arxiv_row_storage_shape_matches_schema() -> None:
    row = normalize_row_data({
        'authors': ['Alice'],
        'submitter': 'Alice',
        'categories': ['cs.AI'],
        'version': 1,
    })

    assert row['authors'] == ['Alice']
    assert row['submitter'] == 'Alice'
    assert row['categories'] == ['cs.AI']
    assert row['version'] == 1


def test_pubmed_build_article_payload_keeps_doi_and_supplementary() -> None:
    record = PubMedRecord(
        id=1,
        title='Title',
        abstract='Abstract',
        journal='Journal',
        authors=['Alice'],
        isbn='',
        pub_date_year=2025,
        language='en',
        country='US',
        publication_types=['Journal Article'],
        mesh_headings=[{
            'DescriptorName': 'Diabetes Mellitus',
            'Qualifiers': ['therapy'],
        }],
        chemicals=[{'Name': 'Metformin', 'RegistryNumber': 'D02'}],
        article_ids=[
            {'pub-id-type': 'pmcid', 'value': 'PMC1'},
            {'pub-id-type': 'pmid', 'value': '1'},
            {'pub-id-type': 'doi', 'value': '10.1000/example'},
        ],
        article_ids_flat={
            'pmcid': 'PMC1',
            'pmid': '1',
            'doi': '10.1000/example',
        },
        keywords=[{
            'type': 'author',
            'keywords': ['Insulin resistance', 'Metformin'],
        }],
        categories=['Research Article'],
        citations=[{
            'pmcid': 'PMC123',
            'pmid': '123',
            'doi': '10.1000/cited',
        }],
        supplementary_materials=[{'label': 'supp-1'}],
        pub_dates={'epub': '2025-01-02'},
    )
    payload = build_article_payload(record)
    assert payload['doi'] == '10.1000/example'
    assert payload['supplementary_json'] == [{'label': 'supp-1'}]
    assert payload['subjects']['keywords'] == [
        'Insulin resistance',
        'Metformin',
    ]
    assert payload['categories'] == [
        'Research Article',
        'Insulin resistance',
        'Metformin',
        'Diabetes Mellitus',
        'therapy',
        'Journal Article',
    ]
    assert payload['citations'] == [{
        'pmcid': 'PMC123',
        'pmid': '123',
        'doi': '10.1000/cited',
    }]
