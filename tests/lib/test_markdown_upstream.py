import pytest
from bs4 import BeautifulSoup

from lib.arxiv_html2md import download_arxiv_html
from lib.upstream import FOREGROUND_PRIORITY, UpstreamBusyError


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_xml_tree_builder_is_available():
    soup = BeautifulSoup('<svg><path d="M0 0"/></svg>', 'xml')

    assert soup.find('svg') is not None


@pytest.mark.anyio
async def test_arxiv_html_fallback_uses_foreground_gate(monkeypatch):
    observed = {}

    class Response:
        headers = {'Content-Type': 'text/html; charset=utf-8'}
        text = (
            '<html><body><article class="ltx_document">'
            'ok'
            '</article></body></html>'
        )
        url = 'https://arxiv.org/html/2501.00001'

    async def fake_fetch_async(url, **kwargs):
        observed['url'] = url
        observed['priority'] = kwargs.get('rate_limit_priority')
        return Response()

    monkeypatch.setattr(
        'lib.arxiv_html2md.fetch_async',
        fake_fetch_async,
    )

    html, source_url = await download_arxiv_html('2501.00001')

    assert 'ltx_document' in html
    assert source_url == Response.url
    assert observed['priority'] == FOREGROUND_PRIORITY


@pytest.mark.anyio
async def test_pubmed_xml_propagates_upstream_busy(monkeypatch):
    from lib.pubmed import fetch_pmc_xml

    async def fake_query_cache_async(_key):
        return None

    async def fake_run_upstream_operation(*_args, **_kwargs):
        raise UpstreamBusyError('busy')

    monkeypatch.setattr('lib.pubmed.query_cache_async', fake_query_cache_async)
    monkeypatch.setattr(
        'lib.pubmed.run_upstream_operation',
        fake_run_upstream_operation,
    )

    with pytest.raises(UpstreamBusyError):
        await fetch_pmc_xml('PMC11839593')
