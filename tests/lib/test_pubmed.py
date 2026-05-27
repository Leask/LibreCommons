from pathlib import Path

import pytest
from dotenv import load_dotenv

from lib.db import clean_db
from lib.pubmed import (
    fetch_pmc_pdf_url,
    fetch_pmc_xml,
    get_pubmed_markdown_content,
    resolve_pmid_to_pmcid,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(dotenv_path=REPO_ROOT / '.env')

REAL_PMID = '39980587'
REAL_PMCID = 'PMC11839593'


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(autouse=True)
async def db_pool_cleanup():
    yield
    await clean_db()


def _normalize_pmcid(value: str) -> str:
    text = (value or '').strip().upper()
    return text if text.startswith('PMC') else f'PMC{text}'


@pytest.mark.anyio
async def test_resolve_pmid_to_pmcid_real():
    pmcid = await resolve_pmid_to_pmcid(REAL_PMID)
    assert pmcid is not None
    assert _normalize_pmcid(str(pmcid)) == REAL_PMCID


@pytest.mark.anyio
async def test_fetch_pmc_xml_real():
    content = await fetch_pmc_xml(REAL_PMCID)
    assert isinstance(content, str)
    assert content
    assert '<article' in content or '<pmc-articleset' in content


@pytest.mark.anyio
async def test_fetch_pmc_pdf_url_real():
    url = await fetch_pmc_pdf_url(REAL_PMCID)
    assert isinstance(url, str)
    assert url.startswith('http')
    assert '.pdf' in url or url.endswith('/pdf') or 'pdf=' in url


@pytest.mark.anyio
async def test_get_pubmed_markdown_content_real():
    _, markdown = await get_pubmed_markdown_content(
        f'PMID:{REAL_PMID}',
        return_content=True,
    )
    assert isinstance(markdown, str)
    assert len(markdown) > 100
    assert '# ' in markdown or '## ' in markdown
