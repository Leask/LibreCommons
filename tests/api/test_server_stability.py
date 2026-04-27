import asyncio

import pytest
import requests

from tests.api.utils import api_path, llm_api_key, md_json_path, meta_path


pytestmark = pytest.mark.e2e


ARXIV_IDENTIFIER = (
    'arxiv:2411.01830'
)
PUBMED_PMC_IDENTIFIER = 'pubmed:PMC10554290'
ARXIV_QUERY_PAYLOAD = {
    'max_results': 3,
    'options': {
        'refine_query': False,
        'rerank': False,
        'refresh': False,
    },
    'topic': 'cuda',
}
PUBMED_QUERY_PAYLOAD = {
    'max_results': 3,
    'options': {
        'refine_query': False,
        'rerank': False,
        'refresh': False,
        'categories': ['Diabetes'],
        'date_range_start': 201901,
        'date_range_end': 202412,
    },
    'topic': 'latest GLP-1 receptor agonist studies',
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
    token = llm_api_key(api_server)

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
            params={'llm_api_key': token},
            json=ARXIV_QUERY_PAYLOAD,
        ),
        asyncio.to_thread(
            _request,
            api_server,
            'post',
            api_path('/query/pubmed'),
            params={'llm_api_key': token},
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
