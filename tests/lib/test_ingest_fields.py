from datetime import datetime

from lib.arxiv import ArxivRecord, build_record_payload, normalize_categories_flat
from lib.pubmed import MedpubRecord, build_article_payload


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


def test_pubmed_build_article_payload_keeps_doi_and_supplementary() -> None:
    record = MedpubRecord(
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
        mesh_headings=[],
        chemicals=[],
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
        supplementary_materials=[{'label': 'supp-1'}],
        pub_dates={'epub': '2025-01-02'},
    )
    payload = build_article_payload(record)
    assert payload['doi'] == '10.1000/example'
    assert payload['supplementary_json'] == [{'label': 'supp-1'}]
