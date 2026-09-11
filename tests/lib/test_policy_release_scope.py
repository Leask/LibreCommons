from scripts.policy_release_repair_fl import (
    DDA_HASH,
    DDA_PATH,
    SOURCE_SLUG,
    destination,
)


def record(url, kind='document_page', digest=None, slug=SOURCE_SLUG):
    return {
        'extras': {'url': url, 'record_type': kind, 'source_slug': slug},
        'text_sha256': bytes.fromhex(digest or '00' * 32),
    }


def test_only_reviewed_statewide_publishers_change_scope():
    assert destination(record('https://floridasbdc.org/services/')) == (
        'fl',
        'US-FL',
        'Florida SBDC Network',
    )
    assert destination(record('https://selectflorida.org/about/')) == (
        'fl',
        'US-FL',
        'SelectFlorida',
    )
    for url in (
        'https://www.miamidade.gov/global/economy/',
        'https://www.strive305hub.com/',
        'https://selectflorida.org.example.com/about/',
        'https://[broken',
    ):
        assert destination(record(url)) is None
    assert destination(record('https://selectflorida.org/', slug='another')) is None


def test_dda_pdf_scope_requires_reviewed_content_not_just_a_discovered_url():
    url = f'https://www.strive305hub.com{DDA_PATH}'
    assert destination(record(url, 'file_text', DDA_HASH)) == (
        'miami',
        'US-FL-MIAMI',
        'Miami Downtown Development Authority',
    )
    assert destination(record(url, 'discovered_file', DDA_HASH)) is None
    assert destination(record(url, 'file_text')) is None
