import pytest

from api import service


@pytest.mark.anyio
async def test_rest_query_helper_defaults_to_full(monkeypatch):
    async def fake_query(topic, max_results, options):
        return [{
            'id': 'arXiv:1234.56789',
            'title': 'A paper',
            'abstract': 'summary',
            'introduction': 'full introduction',
            'extended': {'debug': 'kept in full'},
        }]

    monkeypatch.setattr(service, '_query_arxiv', fake_query)
    request = service.TextRequestArxiv(topic='test')

    result = await service._query_arxiv_endpoint(
        request,
        {'auth_level': 'anonymous'},
        default_profile='full',
    )

    assert result['documents'][0]['introduction'] == 'full introduction'
    assert result['documents'][0]['extended'] == {'debug': 'kept in full'}


@pytest.mark.anyio
async def test_rest_query_helper_can_return_compact_response(monkeypatch):
    async def fake_query(topic, max_results, options):
        return [{
            'id': 'arXiv:1234.56789',
            'title': 'A paper',
            'abstract': 'a' * 1000,
            'introduction': 'full introduction',
            'url_source': 'https://arxiv.org/abs/1234.56789',
        }]

    monkeypatch.setattr(service, '_query_arxiv', fake_query)
    request = service.TextRequestArxiv(
        topic='test',
        profile='compact',
        abstract_chars=300,
    )

    payload = await service._query_arxiv_endpoint(
        request,
        {'auth_level': 'anonymous'},
        default_profile='full',
    )

    compact = payload['documents'][0]
    assert 'introduction' not in compact
    assert compact['abstract'].endswith('...[truncated]')
    assert payload['_context']['profile'] == 'compact'


@pytest.mark.anyio
async def test_mcp_query_helper_defaults_to_compact(monkeypatch):
    async def fake_query(topic, max_results, options):
        return [{
            'id': 'PMCID:PMC123',
            'title': 'Article',
            'abstract': 'a' * 1000,
            'introduction': 'large intro',
            'extended': {'pmid': '123', 'reference_count': 50},
        }]

    monkeypatch.setattr(service, '_query_pubmed', fake_query)
    request = service.TextRequestPubMed(topic='test')

    payload = await service._query_pubmed_endpoint(
        request,
        {'auth_level': 'anonymous'},
        default_profile='compact',
    )

    compact = payload['documents'][0]
    assert 'introduction' not in compact
    assert compact['extended'] == {'pmid': '123'}
    assert payload['_context']['profile'] == 'compact'


@pytest.mark.anyio
async def test_compact_query_helper_supports_requested_fields(monkeypatch):
    async def fake_query(topic, max_results, options):
        return [{
            'id': 'PMCID:PMC123',
            'title': 'Article',
            'abstract': 'summary',
            'introduction': 'large intro',
            'journal': 'Example Journal',
            'citation_count': 5,
            'license': 'CC BY',
        }]

    monkeypatch.setattr(service, '_query_pubmed', fake_query)
    request = service.TextRequestPubMed(
        topic='test',
        fields=['citation_count', 'journal', 'license'],
    )

    payload = await service._query_pubmed_endpoint(
        request,
        {'auth_level': 'anonymous'},
        default_profile='compact',
    )

    compact = payload['documents'][0]
    assert compact == {
        'id': 'PMCID:PMC123',
        'title': 'Article',
        'citation_count': 5,
        'journal': 'Example Journal',
        'license': 'CC BY',
    }
    assert payload['_context']['returned_fields'] == [
        'id',
        'title',
        'citation_count',
        'journal',
        'license',
    ]
    assert 'abstract' in payload['_context']['omitted_fields']


@pytest.mark.anyio
async def test_query_helper_rejects_fields_with_full_profile(monkeypatch):
    async def fake_query(topic, max_results, options):
        return [{'id': 'arXiv:1234.56789', 'title': 'A paper'}]

    monkeypatch.setattr(service, '_query_arxiv', fake_query)
    request = service.TextRequestArxiv(
        topic='test',
        profile='full',
        fields=['citation_count'],
    )

    with pytest.raises(service.HTTPException) as exc_info:
        await service._query_arxiv_endpoint(
            request,
            {'auth_level': 'anonymous'},
            default_profile='full',
        )

    assert exc_info.value.status_code == 400
    assert 'compact profile' in exc_info.value.detail


@pytest.mark.anyio
async def test_query_helper_rejects_unknown_compact_fields(monkeypatch):
    async def fake_query(topic, max_results, options):
        return [{'id': 'arXiv:1234.56789', 'title': 'A paper'}]

    monkeypatch.setattr(service, '_query_arxiv', fake_query)
    request = service.TextRequestArxiv(
        topic='test',
        profile='compact',
        fields=['unknown_field'],
    )

    with pytest.raises(service.HTTPException) as exc_info:
        await service._query_arxiv_endpoint(
            request,
            {'auth_level': 'anonymous'},
            default_profile='full',
        )

    assert exc_info.value.status_code == 400
    assert 'Unsupported compact fields' in exc_info.value.detail


@pytest.mark.anyio
async def test_markdown_helper_preserves_rest_default_full(monkeypatch):
    async def fake_markdown(identifier, return_content=True):
        return None, '0123456789' * 100

    monkeypatch.setattr(service, 'get_markdown_by_id', fake_markdown)

    payload = await service._get_md_json_endpoint(
        'arXiv:1234.56789',
        profile=None,
        start_char=0,
        max_chars=None,
        full=False,
        default_profile='full',
    )

    assert payload['markdown'] == '0123456789' * 100


@pytest.mark.anyio
async def test_markdown_helper_supports_bounded_agent_response(monkeypatch):
    async def fake_markdown(identifier, return_content=True):
        return None, '0123456789' * 100

    monkeypatch.setattr(service, 'get_markdown_by_id', fake_markdown)

    payload = await service._get_md_json_endpoint(
        'arXiv:1234.56789',
        profile=None,
        start_char=5,
        max_chars=20,
        full=False,
        default_profile='compact',
    )

    assert payload['markdown'] == ('0123456789' * 100)[5:25]
    assert payload['start_char'] == 5
    assert payload['next_start_char'] == 25
    assert payload['_context']['profile'] == 'compact'


def test_openapi_documents_rest_compact_capable_response_models():
    schema = service.app.openapi()

    arxiv_response = schema['paths']['/api/query/arxiv']['post'][
        'responses'
    ]['200']['content']['application/json']['schema']
    markdown_response = schema['paths']['/api/markdown/json/{identifier}'][
        'get'
    ]['responses']['200']['content']['application/json']['schema']

    document_schema = schema['components']['schemas']['SearchDocumentItem']

    assert arxiv_response['$ref'].endswith('/SearchDocumentsResp')
    assert markdown_response['$ref'].endswith('/BoundedMarkdownResponse')
    assert 'introduction' in document_schema['properties']
    assert 'url_source' in document_schema['properties']
