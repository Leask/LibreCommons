from scripts.backfill_legacy_main_source import (
    infer_arxiv_publish_date,
    normalize_doi,
    normalize_pmcid,
    normalize_pmid,
    normalize_pubmed_row,
    pubmed_missing_select_sql,
    pubmed_needed_select_sql,
    pubmed_tail_select_sql,
    pubmed_vector_select_sql,
)


def test_normalize_pmid_keeps_digits_from_legacy_text() -> None:
    assert normalize_pmid('PMID: 12A34') == 1234
    assert normalize_pmid('no digits') is None


def test_normalize_pmcid_accepts_prefixed_and_numeric_values() -> None:
    assert normalize_pmcid('PMC123.2') == 123
    assert normalize_pmcid('123') == 123


def test_normalize_doi_strips_polluted_pubmed_suffixes() -> None:
    assert (
        normalize_doi('DOI:10.3390/example.PMID:123;PMCID:PMC456')
        == '10.3390/example'
    )


def test_infer_arxiv_publish_date_uses_month_precision() -> None:
    assert infer_arxiv_publish_date('2604.11720', 202604) == 20260400
    assert infer_arxiv_publish_date('hep-th/9901001', None) == 19990100


def test_normalize_pubmed_row_merges_keywords_into_subjects() -> None:
    row = {
        'pmcid': 'PMC123',
        'pmid': 'PMID: 456',
        'doi': '10.1000/example',
        'title': '',
        'dates_json': {'epub': '2025-01-02'},
        'subjects_json': {'heading': ['Research Article']},
        'keywords': ['Diabetes', 'Research Article'],
        'categories_flat': ['Clinical Trial'],
        'authors': ['Alice'],
    }

    payload = normalize_pubmed_row(row)

    assert payload is not None
    assert payload['pmcid'] == 123
    assert payload['pmid'] == 456
    assert payload['title'] == ''
    assert payload['subjects']['keywords'] == [
        'Diabetes',
        'Research Article',
    ]
    assert payload['categories'] == [
        'Clinical Trial',
        'Research Article',
        'Diabetes',
    ]
    assert payload['publish_date'] == 20250102


def test_pubmed_vector_select_uses_pmcid_batch() -> None:
    sql = pubmed_vector_select_sql([123, 456])

    assert 'pubmed.ts_pubmed_embed_abstract_srv' in sql
    assert 'article.pmcid = requested.pmcid' in sql
    assert '[123, 456]' in sql


def test_pubmed_needed_select_uses_target_temp_tables() -> None:
    sql = pubmed_needed_select_sql(last_id=10, limit=20)

    assert 'target_pubmed_existing' in sql
    assert 'target_pubmed_refresh' in sql
    assert 'article.article_id > 10' in sql
    assert 'LIMIT 20' in sql


def test_pubmed_missing_select_uses_target_existing_only() -> None:
    sql = pubmed_missing_select_sql(last_id=10, limit=20)

    assert 'target_pubmed_existing' in sql
    assert 'target_pubmed_refresh' not in sql
    assert 'NOT EXISTS' in sql
    assert 'LIMIT 20' in sql


def test_pubmed_tail_select_uses_pmcid_threshold() -> None:
    sql = pubmed_tail_select_sql(
        last_id=100,
        limit=50,
        min_pmcid=12283213,
        include_vectors=False,
    )

    assert 'article.article_id > 100' in sql
    assert '> 12283213' in sql
    assert 'NULL::text AS vector' in sql
