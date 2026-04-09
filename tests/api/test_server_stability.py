import asyncio

import pytest
import requests

from tests.api.utils import api_path, gemini_token, md_json_path, meta_path


ARXIV_IDENTIFIER = (
    'arxiv:hash:4e79ffcc8642098af52e733594a267d57630a85ad8193a86e7317df575c2d807'
)
PUBMED_PMC_IDENTIFIER = 'pubmed:pmcid:10554290'
ARXIV_QUERY_PAYLOAD = {
    'max_results': 3,
    'options': {
        'refine_query': False,
        'rerank': False,
        'refresh': False,
        'title_bm25_weight': 0.2,
        'abstract_bm25_weight': 0.1,
        'introduction_bm25_weight': 0.0,
        'abstract_vector_weight': 0.0,
        'introduction_vector_weight': 0.0,
        'reference_weight': 0.1,
        'date_weight': 0.1,
    },
    'query': 'cuda',
}
PUBMED_QUERY_PAYLOAD = {
    'max_results': 3,
    'options': {
        'refine_query': False,
        'rerank': False,
        'refresh': False,
        'title_bm25_weight': 0.2,
        'abstract_bm25_weight': 0.1,
        'introduction_bm25_weight': 0.1,
        'abstract_vector_weight': 0.2,
        'introduction_vector_weight': 0.2,
        'reference_weight': 0.1,
        'date_weight': 0.1,
        'categories': ['Diabetes'],
        'date_range_start': 201901,
        'date_range_end': 202412,
    },
    'query': 'latest GLP-1 receptor agonist studies',
}


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def _request(api_server, method: str, path: str, **kwargs):
    url = f'http://127.0.0.1:{api_server.port}{path}'
    return requests.request(method.upper(), url, timeout=120, **kwargs)


@pytest.mark.anyio
async def test_api_server_handles_multiple_concurrent_requests(api_server):
    api_server.reset_log_cursor()
    token = gemini_token(api_server)

    responses = await asyncio.gather(
        asyncio.to_thread(
            _request,
            api_server,
            'get',
            api_path('/knowledge/cutoff'),
        ),
        asyncio.to_thread(
            _request,
            api_server,
            'get',
            meta_path(ARXIV_IDENTIFIER),
        ),
        asyncio.to_thread(
            _request,
            api_server,
            'get',
            meta_path(PUBMED_PMC_IDENTIFIER),
        ),
        asyncio.to_thread(
            _request,
            api_server,
            'get',
            md_json_path(ARXIV_IDENTIFIER),
        ),
        asyncio.to_thread(
            _request,
            api_server,
            'post',
            api_path('/query/arxiv'),
            params={'gemini_token': token},
            json=ARXIV_QUERY_PAYLOAD,
        ),
        asyncio.to_thread(
            _request,
            api_server,
            'post',
            api_path('/query/pubmed'),
            params={'gemini_token': token},
            json=PUBMED_QUERY_PAYLOAD,
        ),
    )

    warnings = api_server.drain_warnings()
    assert not warnings, (
        'Server emitted warnings/errors during concurrent traffic:\n'
        + '\n'.join(warnings)
    )

    for response in responses:
        assert response.status_code == 200, response.text
