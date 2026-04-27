import pytest

from tests.api.query_e2e_helpers import (
    build_arxiv_no_filter_payload,
    build_arxiv_payload,
    build_pubmed_payload,
)
from tests.api.utils import api_path, llm_api_key, request


pytestmark = [pytest.mark.e2e, pytest.mark.full_flow]


@pytest.fixture(scope='session')
def arxiv_data(api_server):
    token = llm_api_key(api_server)
    response = request(
        api_server,
        'post',
        api_path('/query/arxiv'),
        params={'llm_api_key': token},
        json=build_arxiv_payload(),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    documents = data.get('documents') or []
    if not documents:
        pytest.skip(
            'arXiv query returned no documents; '
            'cannot run downstream tests.'
        )
    return data


@pytest.fixture(scope='session')
def pubmed_data(api_server):
    token = llm_api_key(api_server)
    response = request(
        api_server,
        'post',
        api_path('/query/pubmed'),
        params={'llm_api_key': token},
        json=build_pubmed_payload(),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    documents = data.get('documents') or []
    if not documents:
        pytest.skip(
            'PubMed query returned no documents; '
            'cannot run downstream tests.'
        )
    return data


def test_arxiv_query(arxiv_data):
    documents = arxiv_data.get('documents') or []
    assert documents, 'arXiv response contained no documents.'
    first_paper = documents[0]
    assert first_paper['id'].startswith('arXiv:')
    assert isinstance(first_paper.get('url'), str)
    assert 'url_ii' not in first_paper
    assert isinstance(first_paper.get('url_source'), str)
    assert isinstance(first_paper.get('url_markdown'), str)
    extended = first_paper.get('extended') or {}
    assert isinstance(extended, dict)
    assert 'id' not in extended


def test_arxiv_query_without_filters(api_server):
    api_server.reset_log_cursor()
    response = request(
        api_server,
        'post',
        api_path('/query/arxiv'),
        json=build_arxiv_no_filter_payload(),
    )
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    documents = response.json().get('documents') or []
    assert documents, 'No documents returned from no-filter arXiv query.'


def test_pubmed_query(pubmed_data):
    documents = pubmed_data.get('documents') or []
    assert documents, 'PubMed response contained no documents.'
    first_article = documents[0]
    assert (
        first_article['id'].startswith('PMCID:PMC')
        or first_article['id'].startswith('PMID:')
    )
    assert isinstance(first_article.get('url'), str)
    assert 'url_ii' not in first_article
    assert isinstance(first_article.get('url_source'), str)
    assert isinstance(first_article.get('url_markdown'), str)
    extended = first_article.get('extended') or {}
    assert isinstance(extended, dict)
    assert 'pmcid' not in extended
