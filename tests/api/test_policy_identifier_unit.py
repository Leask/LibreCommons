import pytest

from lib.retrieval import parse_identifier


pytestmark = pytest.mark.unit


def test_parse_identifier_accepts_policy_us_ca_document_id():
    doc_id = '00000000-0000-0000-0000-000000000000'

    source, id_type, value = parse_identifier(f'policy:us-ca:{doc_id}')

    assert source == 'policy_ca'
    assert id_type == 'doc_id'
    assert value == doc_id


def test_parse_identifier_rejects_invalid_policy_uuid():
    with pytest.raises(ValueError):
        parse_identifier('policy:us-ca:not-a-uuid')


def test_parse_identifier_rejects_non_document_policy_entrypoints():
    doc_id = '00000000-0000-0000-0000-000000000000'

    with pytest.raises(ValueError):
        parse_identifier(f'policy_ca:doc_text_id:{doc_id}')
    with pytest.raises(ValueError):
        parse_identifier(f'policy_ca:chunk_id:{doc_id}')


def test_parse_identifier_accepts_pubmed_pm_alias():
    source, id_type, value = parse_identifier('pubmed:PM25533501')

    assert source == 'pubmed'
    assert id_type == 'pmid'
    assert value == '25533501'


def test_parse_identifier_accepts_arxiv_doi():
    source, id_type, value = parse_identifier(
        'arxiv:doi:10.48550/arXiv.2411.01830'
    )

    assert source == 'arxiv'
    assert id_type == 'doi'
    assert value == '10.48550/arXiv.2411.01830'
