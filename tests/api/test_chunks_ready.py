from pathlib import Path

import pytest
from dotenv import load_dotenv

from lib.tools import get_chunks_ready, query_chunks_in_document
from tests.api.policy_ca_data import get_policy_ca_sample


pytestmark = pytest.mark.e2e


REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(dotenv_path=REPO_ROOT / '.env')

ARXIV_IDENTIFIER = (
    'arxiv:2411.01830'
)
PUBMED_IDENTIFIER = 'pubmed:PMC10554290'


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(scope='module')
def policy_doc_identifier() -> str:
    sample = get_policy_ca_sample()
    doc_id = sample['doc_id']
    return f'policy:us-ca:{doc_id}'


@pytest.mark.anyio
async def test_get_chunks_ready_arxiv_real():
    result = await get_chunks_ready(ARXIV_IDENTIFIER)
    assert result is True


@pytest.mark.anyio
async def test_query_chunks_in_document_arxiv_real():
    results = await query_chunks_in_document(
        ARXIV_IDENTIFIER,
        ['CUDA programming model'],
        limit=3,
    )
    assert isinstance(results, list)
    assert len(results) <= 3
    assert results
    assert all(isinstance(item, str) and item.strip() for item in results)


@pytest.mark.anyio
async def test_get_chunks_ready_pubmed_real():
    result = await get_chunks_ready(PUBMED_IDENTIFIER)
    assert result is True


@pytest.mark.anyio
async def test_query_chunks_in_document_pubmed_real():
    results = await query_chunks_in_document(
        PUBMED_IDENTIFIER,
        ['clinical study outcomes'],
        limit=3,
    )
    assert isinstance(results, list)
    assert len(results) <= 3
    assert results
    assert all(isinstance(item, str) and item.strip() for item in results)


@pytest.mark.anyio
async def test_query_chunks_in_document_policy_real(policy_doc_identifier: str):
    results = await query_chunks_in_document(
        policy_doc_identifier,
        ['stormwater management'],
        limit=2,
    )
    assert isinstance(results, list)
    assert len(results) <= 2
    assert all(isinstance(item, str) for item in results)


@pytest.mark.anyio
async def test_query_chunks_in_document_invalid_identifier():
    with pytest.raises(ValueError):
        await query_chunks_in_document(
            'invalid-id',
            ['keyword'],
            limit=1,
        )
