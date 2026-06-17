from lib.github_chunking import chunk_github_markdown, count_utf8_bytes


def test_github_markdown_chunking_prefers_heading_sections():
    markdown = (
        '# Title\n\n'
        'Intro paragraph.\n\n'
        '## Alpha\n\n'
        'Alpha details.\n\n'
        '## Beta\n\n'
        'Beta details.'
    )

    result = chunk_github_markdown(
        markdown,
        target_bytes=40,
        max_bytes=80,
        overlap_blocks=0,
    )

    assert result.warnings == ()
    assert result.chunks == [
        '# Title\n\nIntro paragraph.',
        '## Alpha\n\nAlpha details.',
        '## Beta\n\nBeta details.',
    ]


def test_github_markdown_chunking_ignores_headings_inside_fences():
    markdown = (
        '# Title\n\n'
        '```markdown\n'
        '## Not a heading boundary\n'
        '```\n\n'
        '## Next\n\n'
        'Body.'
    )

    result = chunk_github_markdown(
        markdown,
        target_bytes=50,
        max_bytes=120,
        overlap_blocks=0,
    )

    assert len(result.chunks) == 2
    assert '## Not a heading boundary' in result.chunks[0]
    assert result.chunks[1].startswith('## Next')


def test_github_markdown_chunking_splits_long_text_by_utf8_bytes():
    markdown = '没有标题。' + ('非常长的中文句子' * 80)

    result = chunk_github_markdown(
        markdown,
        target_bytes=120,
        max_bytes=180,
        overlap_blocks=0,
    )

    assert 'markdown headings not found' in result.warnings[0]
    assert any('utf-8 bytes' in warning for warning in result.warnings)
    assert len(result.chunks) > 1
    assert all(count_utf8_bytes(chunk) <= 180 for chunk in result.chunks)
    assert ''.join(result.chunks).replace(' ', '') == markdown
