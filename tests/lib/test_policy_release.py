from scripts.policy_release import normalize_code, split_text


def test_chunk_offsets_and_no_loss():
    text = ('# A title\n\nA sentence. ' * 200) + '最後一段文字'
    chunks = list(split_text(text))
    assert ''.join(content for _, _, content in chunks) == text
    assert all(text[start:end] == content for start, end, content in chunks)
    assert all(0 < len(content) <= 1536 for _, _, content in chunks)


def test_long_unbroken_and_unicode_text():
    for text in ('x' * 5000, '政策😀' * 4000, '  short record\n'):
        chunks = list(split_text(text))
        assert ''.join(content for _, _, content in chunks) == text
        assert all(end - start == len(content) for start, end, content in chunks)


def test_blank_text_has_no_chunks():
    assert list(split_text(' \n\t ')) == []


def test_whitespace_gaps_keep_exact_source_offsets():
    text = 'First paragraph.\n\n' + ('\f \n' * 3000) + 'Last paragraph.'
    chunks = list(split_text(text))
    previous = 0
    for start, end, content in chunks:
        assert not text[previous:start].strip()
        assert text[start:end] == content
        assert content.strip()
        previous = end
    assert not text[previous:].strip()


def test_jurisdiction_normalization_preserves_regime():
    assert normalize_code('us:fl:miami') == 'US-FL-MIAMI'
    assert normalize_code('KZ-AIFC') == 'KZ-AIFC'
