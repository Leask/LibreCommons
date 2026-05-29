import asyncio

from lib import tools
from lib.retrieval import parse_identifier


def test_parse_identifier_supports_github_document_ids():
    source, id_type, value = parse_identifier(
        'GitHub:Intelligent-Internet/II-Commons-dev@main:docs/README.md'
    )

    assert source == 'github'
    assert id_type == 'repo_path'
    assert value == 'intelligent-internet/ii-commons-dev@main:docs/README.md'


def test_get_meta_by_id_dispatches_to_github(monkeypatch):
    called = []

    async def fake_get(identifier):
        called.append(identifier)
        return {'id': identifier, 'title': 'README'}

    monkeypatch.setattr(tools, 'get_github_document_meta_by_id', fake_get)

    result = asyncio.run(
        tools.get_meta_by_id(
            'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'
        )
    )

    assert called == [
        'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'
    ]
    assert result['title'] == 'README'


def test_get_markdown_by_id_dispatches_to_github(monkeypatch):
    called = []

    async def fake_get(identifier, *, return_content=False, fast=False):
        called.append((identifier, return_content, fast))
        return None, '# README'

    monkeypatch.setattr(tools, 'get_github_markdown_content', fake_get)

    result = asyncio.run(
        tools.get_markdown_by_id(
            'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md',
            return_content=True,
            fast=True,
        )
    )

    assert called == [(
        'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md',
        True,
        True,
    )]
    assert result == (None, '# README')
