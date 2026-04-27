import asyncio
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
from lib.pubmed import (
    PubMedPMCOAIHarvester,
    PubMedRecord,
    build_article_payload,
    pack_pubmed_meta,
)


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


def test_arxiv_build_record_payload_normalizes_first_doi() -> None:
    record = ArxivRecord(
        paper_id='2501.01234',
        submitter='Alice Submitter',
        title='Example',
        abstract='Abstract',
        authors=['Alice'],
        comments='',
        journal_ref='',
        doi='https://doi.org/10.1007/JHEP02(2024)023, 10.9999/second',
        report_no='',
        categories=['cs.LG'],
        license='',
        created=datetime(2025, 1, 1),
        updated=datetime(2025, 1, 2),
        version=2,
    )

    payload = build_record_payload(record)

    assert payload['doi'] == '10.1007/JHEP02(2024)023'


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
        open_access=True,
    )
    payload = build_article_payload(record)
    assert payload['doi'] == '10.1000/example'
    assert payload['open_access'] is True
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


def test_pubmed_build_article_payload_normalizes_first_doi() -> None:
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
        publication_types=[],
        mesh_headings=[],
        chemicals=[],
        article_ids=[{'pub-id-type': 'pmc', 'value': 'PMC1'}],
        article_ids_flat={
            'pmc': 'PMC1',
            'doi': 'doi:10.1000/example; 10.1000/second',
        },
    )

    payload = build_article_payload(record)

    assert payload['doi'] == '10.1000/example'


def test_pack_pubmed_meta_exposes_citation_and_reference_counts() -> None:
    packed = pack_pubmed_meta(
        {
            'pmcid': 123,
            'pmid': 456,
            'title': 'Example',
            'reference_count': 42,
            'citation_count': 7,
            'citation_score': 0.64,
            'impact_score': 1.25,
        }
    )

    assert 'reference_count' not in packed
    assert packed['extended']['reference_count'] == 42
    assert packed['citation_count'] == 7
    assert 'citation_count' not in packed['extended']
    assert 'citation_score' not in packed
    assert 'impact_score' not in packed
    assert packed['extended']['citation_score'] == 0.64
    assert packed['extended']['impact_score'] == 1.25
    assert 'publish_date' in packed
    assert 'pub_date' not in packed
    assert 'url' in packed
    assert 'url_ii' not in packed
    assert packed['id'] == 'PMCID:PMC123'
    assert packed['extended']['pmid'] == '456'
    assert 'pmcid' not in packed['extended']
    assert '_id' not in packed['extended']
    assert 'hash' not in packed['extended']


def test_pack_pubmed_meta_normalizes_external_identifiers() -> None:
    packed = pack_pubmed_meta(
        {
            'pmcid': 'PMC5960494.1',
            'pmid': 'PMID:29541978',
            'title': 'Example',
        }
    )

    assert packed['id'] == 'PMCID:PMC5960494'
    assert packed['extended']['pmid'] == '29541978'
    assert 'pmcid' not in packed['extended']


def test_pubmed_build_article_payload_keeps_unknown_open_access() -> None:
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
        publication_types=[],
        mesh_headings=[],
        chemicals=[],
        article_ids=[{'pub-id-type': 'pmc', 'value': 'PMC1'}],
        article_ids_flat={'pmc': 'PMC1'},
    )

    payload = build_article_payload(record)

    assert payload['open_access'] is None
    assert payload['reference_count'] == 0


def test_pubmed_build_article_payload_extracts_pmid_digits() -> None:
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
        publication_types=[],
        mesh_headings=[],
        chemicals=[],
        article_ids=[
            {'pub-id-type': 'pmc', 'value': 'PMC1'},
            {'pub-id-type': 'pmid', 'value': 'PMID: 12A34'},
        ],
        article_ids_flat={'pmc': 'PMC1', 'pmid': 'PMID: 12A34'},
    )

    payload = build_article_payload(record)

    assert payload['pmid'] == '1234'


def test_pubmed_oai_persist_uses_merge_upsert(monkeypatch) -> None:
    from lib import pubmed as pubmed_module

    query_calls = []
    citation_calls = []

    async def fake_fetch_existing_identifiers(pmcids, pmids):
        assert pmcids == ['1']
        assert pmids == ['11']
        return {'1'}, {'11'}

    async def fake_query(sql, values=None):
        query_calls.append((sql, values))
        return []

    async def fake_persist_pubmed_citations(by_pmcid, citations):
        citation_calls.append((by_pmcid, citations))

    monkeypatch.setattr(
        pubmed_module,
        'fetch_existing_identifiers',
        fake_fetch_existing_identifiers,
    )
    monkeypatch.setattr(pubmed_module, 'query', fake_query)
    monkeypatch.setattr(
        pubmed_module,
        'persist_pubmed_citations',
        fake_persist_pubmed_citations,
    )

    record = PubMedRecord(
        id=1,
        title='Updated title',
        abstract='Updated abstract',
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
            {'pub-id-type': 'pmc', 'value': 'PMC1'},
            {'pub-id-type': 'pmid', 'value': '11'},
        ],
        article_ids_flat={'pmc': 'PMC1', 'pmid': '11'},
        categories=['Research Article'],
        pub_dates={'epub': '2025-01-02'},
        open_access=False,
    )

    inserted, updated, skipped = asyncio.run(
        PubMedPMCOAIHarvester().persist_records([record])
    )

    assert inserted == 0
    assert updated == 1
    assert skipped == 0
    article_sql = next(
        sql for sql, _values in query_calls
        if 'INSERT INTO' in sql and 'data_pubmed' in sql
    )
    article_values = next(
        values for sql, values in query_calls
        if 'INSERT INTO' in sql and 'data_pubmed' in sql
    )
    assert 'ON CONFLICT (pmcid) DO UPDATE SET' in article_sql
    compact_sql = ' '.join(article_sql.split())
    assert "COALESCE( NULLIF(EXCLUDED.title, ''), existing.title )" in compact_sql
    assert 'open_access = EXCLUDED.open_access' in article_sql
    assert 'OR EXCLUDED.open_access' not in article_sql
    assert False in article_values
    assert 'subjects = COALESCE(' in article_sql
    assert 'existing.subjects || EXCLUDED.subjects' not in article_sql
    assert 'WHEN cardinality(EXCLUDED.categories) > 0' in article_sql
    assert 'updated_at = CURRENT_TIMESTAMP' in article_sql
    assert 'reference_count = GREATEST(' in article_sql
    assert 'ingest_ts = CURRENT_TIMESTAMP' not in article_sql
    assert 'DO NOTHING' not in article_sql
    assert citation_calls == [('1', [])]


def test_pubmed_oai_persist_skips_unknown_open_access(monkeypatch) -> None:
    from lib import pubmed as pubmed_module

    query_calls = []

    async def fake_fetch_existing_identifiers(pmcids, pmids):
        assert pmcids == ['2']
        assert pmids == []
        return {'2'}, set()

    async def fake_query(sql, values=None):
        query_calls.append((sql, values))
        return []

    async def fake_persist_pubmed_citations(by_pmcid, citations):
        assert by_pmcid == '2'
        assert citations == []

    monkeypatch.setattr(
        pubmed_module,
        'fetch_existing_identifiers',
        fake_fetch_existing_identifiers,
    )
    monkeypatch.setattr(pubmed_module, 'query', fake_query)
    monkeypatch.setattr(
        pubmed_module,
        'persist_pubmed_citations',
        fake_persist_pubmed_citations,
    )

    record = PubMedRecord(
        id=2,
        title='Updated title',
        abstract='Updated abstract',
        journal='Journal',
        authors=['Alice'],
        isbn='',
        pub_date_year=2025,
        language='en',
        country='US',
        publication_types=['Journal Article'],
        mesh_headings=[],
        chemicals=[],
        article_ids=[{'pub-id-type': 'pmc', 'value': 'PMC2'}],
        article_ids_flat={'pmc': 'PMC2'},
        pub_dates={'epub': '2025-01-02'},
    )

    inserted, updated, skipped = asyncio.run(
        PubMedPMCOAIHarvester().persist_records([record])
    )

    assert inserted == 0
    assert updated == 1
    assert skipped == 0
    article_sql = next(
        sql for sql, _values in query_calls
        if 'INSERT INTO' in sql and 'data_pubmed' in sql
    )
    assert 'open_access' not in article_sql


def test_pubmed_pmc_oai_persist_caches_markdown_best_effort(monkeypatch) -> None:
    from lib import pubmed as pubmed_module

    query_calls = []
    cached_calls = []

    async def fake_fetch_existing_identifiers(pmcids, pmids):
        assert pmcids == ['3']
        assert pmids == []
        return set(), set()

    async def fake_query(sql, values=None):
        query_calls.append((sql, values))
        return []

    async def fake_persist_pubmed_citations(by_pmcid, citations):
        assert by_pmcid == '3'
        assert citations == []

    async def fake_cache_pubmed_markdown_xml(standard_id, xml_content):
        cached_calls.append((standard_id, xml_content))
        return 'https://example.invalid/index.md', '# Title'

    monkeypatch.setattr(
        pubmed_module,
        'fetch_existing_identifiers',
        fake_fetch_existing_identifiers,
    )
    monkeypatch.setattr(pubmed_module, 'query', fake_query)
    monkeypatch.setattr(
        pubmed_module,
        'persist_pubmed_citations',
        fake_persist_pubmed_citations,
    )
    monkeypatch.setattr(
        pubmed_module,
        '_cache_pubmed_markdown_xml',
        fake_cache_pubmed_markdown_xml,
    )

    record = PubMedRecord(
        id=3,
        title='Updated title',
        abstract='Updated abstract',
        journal='Journal',
        authors=['Alice'],
        isbn='',
        pub_date_year=2025,
        language='en',
        country='US',
        publication_types=['Journal Article'],
        mesh_headings=[],
        chemicals=[],
        article_ids=[{'pub-id-type': 'pmc', 'value': 'PMC3'}],
        article_ids_flat={'pmc': 'PMC3'},
        pub_dates={'epub': '2025-01-02'},
        raw_article_xml='<article><body><sec><title>Introduction</title></sec></body></article>',
    )

    inserted, updated, skipped = asyncio.run(
        PubMedPMCOAIHarvester().persist_records([record])
    )

    assert inserted == 1
    assert updated == 0
    assert skipped == 0
    assert cached_calls == [(
        'PMCID:PMC3',
        '<article><body><sec><title>Introduction</title></sec></body></article>',
    )]
    assert any('data_pubmed' in sql for sql, _values in query_calls)


def test_pubmed_pmc_oai_persist_keeps_metadata_when_cache_fails(monkeypatch) -> None:
    from lib import pubmed as pubmed_module

    query_calls = []

    async def fake_fetch_existing_identifiers(pmcids, pmids):
        assert pmcids == ['4']
        assert pmids == []
        return set(), set()

    async def fake_query(sql, values=None):
        query_calls.append((sql, values))
        return []

    async def fake_persist_pubmed_citations(by_pmcid, citations):
        assert by_pmcid == '4'
        assert citations == []

    async def fake_cache_pubmed_markdown_xml(standard_id, xml_content):
        del standard_id, xml_content
        raise RuntimeError('s3 unavailable')

    monkeypatch.setattr(
        pubmed_module,
        'fetch_existing_identifiers',
        fake_fetch_existing_identifiers,
    )
    monkeypatch.setattr(pubmed_module, 'query', fake_query)
    monkeypatch.setattr(
        pubmed_module,
        'persist_pubmed_citations',
        fake_persist_pubmed_citations,
    )
    monkeypatch.setattr(
        pubmed_module,
        '_cache_pubmed_markdown_xml',
        fake_cache_pubmed_markdown_xml,
    )

    record = PubMedRecord(
        id=4,
        title='Updated title',
        abstract='Updated abstract',
        journal='Journal',
        authors=['Alice'],
        isbn='',
        pub_date_year=2025,
        language='en',
        country='US',
        publication_types=['Journal Article'],
        mesh_headings=[],
        chemicals=[],
        article_ids=[{'pub-id-type': 'pmc', 'value': 'PMC4'}],
        article_ids_flat={'pmc': 'PMC4'},
        pub_dates={'epub': '2025-01-02'},
        raw_article_xml='<article><body /></article>',
    )

    inserted, updated, skipped = asyncio.run(
        PubMedPMCOAIHarvester().persist_records([record])
    )

    assert inserted == 1
    assert updated == 0
    assert skipped == 0
    assert any('data_pubmed' in sql for sql, _values in query_calls)
