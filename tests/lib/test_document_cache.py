import hashlib

import pytest

from lib import document as document_module
from lib.s3 import DEFAULT_S3_REGION_NAME, default_s3_region_name
from lib.document import (
    cached_markdown,
    document_asset_key,
    document_cache_prefix,
    document_markdown_key,
    download_cached_markdown,
    get_document_cache_bucket,
    normalize_standard_document_id,
    public_url_for_key,
    s3_uri_for_key,
)


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_document_cache_key_uses_standard_id_hash_layout():
    standard_id = normalize_standard_document_id('arxiv', '2604.11720')
    digest = hashlib.sha256(standard_id.encode('utf-8')).hexdigest()

    assert standard_id == 'arxiv:2604.11720'
    assert document_cache_prefix(standard_id) == (
        f'arxiv/{digest[:2]}/{digest[2:4]}/{digest[4:6]}/2604.11720'
    )
    assert document_markdown_key(standard_id) == (
        f'arxiv/{digest[:2]}/{digest[2:4]}/{digest[4:6]}/'
        '2604.11720/index.md'
    )


def test_document_cache_key_uses_public_pubmed_id():
    standard_id = normalize_standard_document_id('pubmed', 'PMC260411720')
    digest = hashlib.sha256(standard_id.encode('utf-8')).hexdigest()

    assert standard_id == 'PMCID:PMC260411720'
    assert document_markdown_key(standard_id) == (
        f'pmcid/{digest[:2]}/{digest[2:4]}/{digest[4:6]}/'
        'PMC260411720/index.md'
    )


def test_document_cache_key_escapes_path_sensitive_ids():
    standard_id = normalize_standard_document_id('arxiv', 'math/0601001')
    key = document_markdown_key(standard_id)

    assert key.endswith('/math/0601001/index.md')


def test_document_cache_asset_and_url_helpers(monkeypatch):
    monkeypatch.setenv('COMMONS_DOCUMENT_CACHE_BUCKET', 'commons-document-cache')
    monkeypatch.setenv(
        'COMMONS_DOCUMENT_CACHE_PUBLIC_BASE_URL',
        'https://cache.example.test',
    )
    standard_id = normalize_standard_document_id('pubmed', 'PMC1')
    key = document_asset_key(standard_id, 'figure 1.png')

    assert key.endswith('/assets/figure%201.png')
    assert s3_uri_for_key(key) == f's3://commons-document-cache/{key}'
    assert public_url_for_key(key) == f'https://cache.example.test/{key}'


def test_document_cache_bucket_requires_explicit_env(monkeypatch):
    monkeypatch.delenv('COMMONS_DOCUMENT_CACHE_BUCKET', raising=False)

    with pytest.raises(RuntimeError) as exc:
        get_document_cache_bucket()

    assert 'COMMONS_DOCUMENT_CACHE_BUCKET' in str(exc.value)


@pytest.mark.anyio
async def test_cached_markdown_uses_public_cache_when_configured(monkeypatch):
    monkeypatch.setenv('COMMONS_DOCUMENT_CACHE_BUCKET', 'commons-document-cache')
    monkeypatch.setenv(
        'COMMONS_DOCUMENT_CACHE_PUBLIC_BASE_URL',
        'https://cache.example.test',
    )

    async def fake_public_exists(url):
        assert url.startswith('https://cache.example.test/pmcid/')
        return True

    async def fail_s3_exists(*args, **kwargs):
        raise AssertionError('S3 head should not be used for public cache')

    monkeypatch.setattr(
        'lib.document._public_cached_key_exists',
        fake_public_exists,
    )
    monkeypatch.setattr('lib.document.async_s3_key_exists', fail_s3_exists)

    cached = await cached_markdown('PMCID:PMC260411720')

    assert cached is not None
    assert cached.url.startswith('https://cache.example.test/pmcid/')


@pytest.mark.anyio
async def test_download_cached_markdown_uses_public_cache_when_configured(
    monkeypatch,
):
    monkeypatch.setenv('COMMONS_DOCUMENT_CACHE_BUCKET', 'commons-document-cache')
    monkeypatch.setenv(
        'COMMONS_DOCUMENT_CACHE_PUBLIC_BASE_URL',
        'https://cache.example.test',
    )

    async def fake_public_download(url):
        assert url.startswith('https://cache.example.test/arxiv/')
        return '# cached'

    async def fail_s3_download(*args, **kwargs):
        raise AssertionError('S3 download should not be used for public cache')

    monkeypatch.setattr(
        'lib.document._download_public_cached_text',
        fake_public_download,
    )
    monkeypatch.setattr('lib.document.async_download_s3_text', fail_s3_download)

    markdown = await download_cached_markdown('arxiv:2501.00001')

    assert markdown == '# cached'


@pytest.mark.anyio
async def test_cached_markdown_falls_back_to_s3_on_public_probe_error(
    monkeypatch,
):
    monkeypatch.setenv('COMMONS_DOCUMENT_CACHE_BUCKET', 'commons-document-cache')
    monkeypatch.setenv(
        'COMMONS_DOCUMENT_CACHE_PUBLIC_BASE_URL',
        'https://cache.example.test',
    )

    async def fake_public_exists(url):
        return None

    async def fake_s3_exists(bucket, key, **kwargs):
        assert bucket == 'commons-document-cache'
        assert key.endswith('/2501.00001/index.md')
        return True

    monkeypatch.setattr(
        'lib.document._public_cached_key_exists',
        fake_public_exists,
    )
    monkeypatch.setattr('lib.document.async_s3_key_exists', fake_s3_exists)

    cached = await cached_markdown('arxiv:2501.00001')

    assert cached is not None
    assert cached.url.startswith('https://cache.example.test/arxiv/')


@pytest.mark.anyio
async def test_download_cached_markdown_falls_back_to_s3_on_public_miss(
    monkeypatch,
):
    monkeypatch.setenv('COMMONS_DOCUMENT_CACHE_BUCKET', 'commons-document-cache')
    monkeypatch.setenv(
        'COMMONS_DOCUMENT_CACHE_PUBLIC_BASE_URL',
        'https://cache.example.test',
    )

    async def fake_public_download(url):
        return None

    async def fake_s3_download(bucket, key, **kwargs):
        assert bucket == 'commons-document-cache'
        assert key.endswith('/2501.00001/index.md')
        return '# s3 cached'

    monkeypatch.setattr(
        'lib.document._download_public_cached_text',
        fake_public_download,
    )
    monkeypatch.setattr(
        'lib.document.async_download_s3_text',
        fake_s3_download,
    )

    markdown = await download_cached_markdown('arxiv:2501.00001')

    assert markdown == '# s3 cached'


@pytest.mark.anyio
async def test_public_cache_403_is_treated_as_missing(monkeypatch):
    class FakeResponse:
        status_code = 403
        text = '# should not be returned'

        def raise_for_status(self):
            raise AssertionError('403 should be treated as cache miss')

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def head(self, url):
            return FakeResponse()

        async def get(self, url):
            return FakeResponse()

    monkeypatch.setattr(
        document_module.httpx,
        'AsyncClient',
        FakeAsyncClient,
    )

    assert (
        await document_module._public_cached_key_exists(
            'https://cache.example.test/missing.md',
        )
        is False
    )
    assert (
        await document_module._download_public_cached_text(
            'https://cache.example.test/missing.md',
        )
        is None
    )


@pytest.mark.anyio
async def test_public_cache_transport_error_is_treated_as_unavailable(
    monkeypatch,
):
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def head(self, url):
            raise document_module.httpx.ConnectTimeout('timeout')

        async def get(self, url):
            raise document_module.httpx.ConnectTimeout('timeout')

    monkeypatch.setattr(
        document_module.httpx,
        'AsyncClient',
        FakeAsyncClient,
    )

    assert (
        await document_module._public_cached_key_exists(
            'https://cache.example.test/missing.md',
        )
        is None
    )
    assert (
        await document_module._download_public_cached_text(
            'https://cache.example.test/missing.md',
        )
        is None
    )


def test_s3_region_defaults_to_us_west_2(monkeypatch):
    monkeypatch.delenv('AWS_REGION', raising=False)
    monkeypatch.delenv('AWS_DEFAULT_REGION', raising=False)

    assert DEFAULT_S3_REGION_NAME == 'us-west-2'
    assert default_s3_region_name() == 'us-west-2'
