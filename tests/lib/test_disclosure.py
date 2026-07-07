import pytest

from lib.disclosure import (
    bounded_markdown_response,
    compact_search_documents,
    normalize_profile,
    source_from_tool_name,
)


def test_compact_search_documents_omits_large_fields_and_adds_context():
    documents = [
        {
            'id': 'arXiv:1234.56789',
            'title': 'A paper',
            'abstract': 'a' * 1000,
            'introduction': 'b' * 1000,
            'authors': [f'Author {i}' for i in range(20)],
            'organizations': [f'Org {i}' for i in range(20)],
            'categories': [f'cat-{i}' for i in range(20)],
            'doi': '10.48550/arXiv.1234.56789',
            'url_source': 'https://arxiv.org/abs/1234.56789',
            'url_markdown': 'https://example.test/api/markdown/plain/arXiv:1234.56789',
            'extended': {'debug': 'drop me'},
        },
        {'id': 'arXiv:ignored', 'title': 'Ignored'},
    ]

    payload = compact_search_documents(
        documents,
        source='arxiv',
        max_items=1,
        text_chars=300,
    )

    assert isinstance(payload, dict)
    assert len(payload['documents']) == 1
    compact = payload['documents'][0]
    assert compact['id'] == 'arXiv:1234.56789'
    assert compact['abstract'].endswith('...[truncated]')
    assert 'introduction' not in compact
    assert 'extended' not in compact
    assert compact['url_source']
    assert compact['url_markdown']
    assert payload['_context']['profile'] == 'compact'
    assert payload['_context']['truncated'] is True
    assert payload['_context']['full_available'] is True


def test_compact_search_documents_keeps_policy_navigation_fields():
    payload = compact_search_documents(
        [{
            'id': 'Policy:US-CA:abc',
            'title': 'Policy title',
            'abstract': 'summary',
            'url_source': 'https://example.test/source',
            'url_markdown': 'https://example.test/markdown',
            'extended': {
                'jurisdiction_code': 'US-CA',
                'top_chunk_content': 'drop me',
            },
        }],
        source='policy',
        include_context=False,
    )

    assert payload == [{
        'id': 'Policy:US-CA:abc',
        'title': 'Policy title',
        'abstract': 'summary',
        'extended': {'jurisdiction_code': 'US-CA'},
        'url_source': 'https://example.test/source',
        'url_markdown': 'https://example.test/markdown',
    }]


def test_bounded_markdown_response_returns_range_metadata():
    markdown = '0123456789' * 100

    payload = bounded_markdown_response(
        markdown,
        start_char=10,
        max_chars=50,
    )

    assert payload['markdown'] == markdown[10:60]
    assert payload['start_char'] == 10
    assert payload['end_char'] == 60
    assert payload['truncated'] is True
    assert payload['next_start_char'] == 60
    assert payload['_context']['profile'] == 'compact'


def test_bounded_markdown_response_full_profile_preserves_content():
    markdown = 'full text'

    payload = bounded_markdown_response(markdown, profile='full')

    assert payload['markdown'] == markdown
    assert payload['_context']['profile'] == 'full'
    assert payload['_context']['truncated'] is False


def test_normalize_profile_accepts_agent_alias():
    assert normalize_profile(None, 'full') == 'full'
    assert normalize_profile('agent', 'full') == 'compact'
    assert normalize_profile('raw', 'compact') == 'full'


def test_unknown_disclosure_source_fails_closed():
    with pytest.raises(ValueError, match='Unsupported disclosure source'):
        compact_search_documents([], source='unknown')

    with pytest.raises(ValueError, match='Unsupported search tool'):
        source_from_tool_name('unknown_tool')
