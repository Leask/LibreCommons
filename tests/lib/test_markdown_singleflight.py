import asyncio
import threading
from types import SimpleNamespace

import pytest

import lib.arxiv as arxiv_module
import lib.arxiv_html2md as arxiv_html_module
import lib.pubmed as pubmed_module


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_arxiv_markdown_generation_is_single_flight(monkeypatch):
    document_ready = False
    generation_started = asyncio.Event()
    allow_generation = asyncio.Event()
    generation_count = 0

    async def fake_meta(identifier):
        del identifier
        return {
            'id': 'arXiv:9999.10001',
            'categories': [],
            'extended': {'versions': ['v1']},
        }

    async def fake_cached_markdown(standard_id):
        del standard_id
        if document_ready:
            return SimpleNamespace(url='https://cache.test/index.md')
        return None

    async def fake_download_cached_markdown(standard_id):
        del standard_id
        return '# cached paper\n\nbody\n\nconclusion'

    async def fake_generate(*args, **kwargs):
        nonlocal document_ready, generation_count
        del args, kwargs
        generation_count += 1
        generation_started.set()
        await allow_generation.wait()
        document_ready = True
        return (
            '# generated paper\n\nbody\n\nconclusion',
            'https://cache.test/index.md',
        )

    monkeypatch.setattr(
        arxiv_module,
        'get_arxiv_paper_info_by_id',
        fake_meta,
    )
    monkeypatch.setattr(
        arxiv_module,
        'cached_markdown',
        fake_cached_markdown,
    )
    monkeypatch.setattr(
        arxiv_module,
        'download_cached_markdown',
        fake_download_cached_markdown,
    )
    monkeypatch.setattr(
        arxiv_module,
        'html_and_pack_arxiv_markdown',
        fake_generate,
    )

    first = asyncio.create_task(
        arxiv_module.get_arxiv_markdown_content(
            'arXiv:9999.10001',
            return_content=True,
        )
    )
    await generation_started.wait()
    second = asyncio.create_task(
        arxiv_module.get_arxiv_markdown_content(
            'arXiv:9999.10001',
            return_content=True,
        )
    )
    await asyncio.sleep(0)
    allow_generation.set()

    first_result, second_result = await asyncio.gather(first, second)

    assert generation_count == 1
    assert first_result == (
        None,
        '# generated paper\n\nbody\n\nconclusion',
    )
    assert second_result == (
        None,
        '# cached paper\n\nbody\n\nconclusion',
    )


@pytest.mark.anyio
async def test_pubmed_markdown_generation_is_single_flight(monkeypatch):
    document_ready = False
    fetch_started = asyncio.Event()
    allow_fetch = asyncio.Event()
    fetch_count = 0

    async def fake_meta(identifier):
        del identifier
        return {'id': 'PMCID:PMC999910001', 'extended': {}}

    async def fake_cached_markdown(standard_id):
        del standard_id
        if document_ready:
            return SimpleNamespace(url='https://cache.test/index.md')
        return None

    async def fake_download_cached_markdown(standard_id):
        del standard_id
        return '# cached article\n\nbody'

    async def fake_fetch_xml(pmcid):
        nonlocal fetch_count
        del pmcid
        fetch_count += 1
        fetch_started.set()
        await allow_fetch.wait()
        return '<article />'

    async def fake_cache_xml(standard_id, xml_content):
        nonlocal document_ready
        del standard_id, xml_content
        document_ready = True
        return 'https://cache.test/index.md', '# generated article\n\nbody'

    monkeypatch.setattr(
        pubmed_module,
        'get_pubmed_article_info_by_id',
        fake_meta,
    )
    monkeypatch.setattr(
        pubmed_module,
        'cached_markdown',
        fake_cached_markdown,
    )
    monkeypatch.setattr(
        pubmed_module,
        'download_cached_markdown',
        fake_download_cached_markdown,
    )
    monkeypatch.setattr(pubmed_module, 'fetch_pmc_xml', fake_fetch_xml)
    monkeypatch.setattr(
        pubmed_module,
        '_cache_pubmed_markdown_xml',
        fake_cache_xml,
    )

    first = asyncio.create_task(
        pubmed_module.get_pubmed_markdown_content(
            'PMCID:PMC999910001',
            return_content=True,
        )
    )
    await fetch_started.wait()
    second = asyncio.create_task(
        pubmed_module.get_pubmed_markdown_content(
            'PMCID:PMC999910001',
            return_content=True,
        )
    )
    await asyncio.sleep(0)
    allow_fetch.set()

    first_result, second_result = await asyncio.gather(first, second)

    assert fetch_count == 1
    assert first_result == (None, '# generated article\n\nbody')
    assert second_result == (None, '# cached article\n\nbody')


@pytest.mark.anyio
async def test_arxiv_html_parsing_does_not_block_event_loop(monkeypatch):
    original_prepare = arxiv_html_module._prepare_arxiv_html_root
    release = threading.Event()

    def blocking_prepare(html, source_url):
        assert release.wait(timeout=1.0)
        return original_prepare(html, source_url)

    monkeypatch.setattr(
        arxiv_html_module,
        '_prepare_arxiv_html_root',
        blocking_prepare,
    )
    html = '''
    <article class="ltx_document">
      <h1>Responsive parser</h1>
      <p>Body text.</p>
    </article>
    '''
    loop = asyncio.get_running_loop()
    loop.call_later(0.02, release.set)

    markdown = await arxiv_html_module.parse_arxiv_html_to_markdown(
        html,
        'https://arxiv.org/html/9999.10001',
    )

    assert '# Responsive parser' in markdown


@pytest.mark.anyio
async def test_pubmed_jats_render_does_not_block_event_loop(monkeypatch):
    release = threading.Event()

    def blocking_render(xml_content):
        del xml_content
        assert release.wait(timeout=1.0)
        return '# Responsive renderer\n\nBody.'

    async def fake_upload(standard_id, markdown):
        del standard_id, markdown
        return SimpleNamespace(url='https://cache.test/index.md')

    monkeypatch.setattr(
        pubmed_module,
        '_render_pubmed_markdown',
        blocking_render,
    )
    monkeypatch.setattr(pubmed_module, 'upload_markdown', fake_upload)
    loop = asyncio.get_running_loop()
    loop.call_later(0.02, release.set)

    url, markdown = await pubmed_module._cache_pubmed_markdown_xml(
        'PMCID:PMC999910002',
        '<article />',
    )

    assert url == 'https://cache.test/index.md'
    assert markdown == '# Responsive renderer\n\nBody.'
