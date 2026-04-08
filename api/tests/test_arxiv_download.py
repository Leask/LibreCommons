import pytest

from lib.retrieval.arxiv import build_gcs_url, download_arxiv_pdf


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_build_gcs_url():
    new_style = build_gcs_url('2507.00002', 'v1')
    assert (
        new_style
        == 'https://storage.googleapis.com/arxiv-dataset/arxiv/pdf/2507/2507.00002v1.pdf'
    )

    old_style = build_gcs_url('astro-ph/9901001', 'v1')
    assert (
        old_style
        == 'https://storage.googleapis.com/arxiv-dataset/arxiv/astro-ph/pdf/9901/9901001v1.pdf'
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    'paper_id,versions',
    [
        ('astro-ph/9901001', ['v1']),
        ('1706.03762', ['v1']),
    ],
)
async def test_download_arxiv_pdf_real(paper_id: str, versions: list[str]):
    content = await download_arxiv_pdf(paper_id, versions)
    assert content is not None
    assert isinstance(content, bytes)
    assert len(content) > 1024
    assert content.startswith(b'%PDF')
