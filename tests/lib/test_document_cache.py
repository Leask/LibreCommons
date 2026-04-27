import hashlib

import pytest

from lib.s3 import DEFAULT_S3_REGION_NAME, default_s3_region_name
from lib.document import (
    document_asset_key,
    document_cache_prefix,
    document_markdown_key,
    get_document_cache_bucket,
    normalize_standard_document_id,
    public_url_for_key,
    s3_uri_for_key,
)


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

    assert key.endswith('/math%2F0601001/index.md')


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


def test_s3_region_defaults_to_us_west_2(monkeypatch):
    monkeypatch.delenv('AWS_REGION', raising=False)
    monkeypatch.delenv('AWS_DEFAULT_REGION', raising=False)

    assert DEFAULT_S3_REGION_NAME == 'us-west-2'
    assert default_s3_region_name() == 'us-west-2'
