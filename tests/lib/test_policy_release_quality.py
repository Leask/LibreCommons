import pytest

from scripts.policy_release_quality import content_record_reason, corruption_reason


@pytest.mark.parametrize(
    'text',
    [
        'Настоящий закон устанавливает правила финансовых услуг.' * 10,
        '金融法規と公共調達。' * 100,
        'A legal sentence.\n\n' * 100,
        'Page 1\fOrdinary PDF text\fPage 2',
        'Yes.',
    ],
)
def test_valid_languages_and_short_documents_are_not_corruption(text):
    assert corruption_reason(text) is None


@pytest.mark.parametrize(
    ('text', 'reason'),
    [
        ('\x03\x04\x05' * 100, 'unmapped_control_glyphs'),
        ('(cid:17)' * 100, 'unmapped_cid_glyphs'),
        ('\ufffd' * 100, 'unicode_replacement_corruption'),
        (' \n\t\f', 'whitespace_only'),
    ],
)
def test_unreadable_extractions_are_reported(text, reason):
    assert corruption_reason(text) == reason


def test_crawl_queue_references_are_not_full_documents():
    assert content_record_reason('discovered_file') == 'unfetched_file_reference'
    for kind in ('file_text', 'document_page', 'arcgis_feature', None):
        assert content_record_reason(kind) is None
