import pytest

from lib.retrieval import normalize_doi, parse_identifier
from lib.policy_catalog import POLICY_CATALOG


pytestmark = pytest.mark.unit


def test_parse_identifier_accepts_policy_us_ca_document_id():
    doc_id = '00000000-0000-0000-0000-000000000000'

    source, id_type, value = parse_identifier(f'policy:us-ca:{doc_id}')

    assert source == 'policy'
    assert id_type == 'doc_id'
    assert value == doc_id


@pytest.mark.parametrize('jurisdiction', [item.public_code.lower() for item in POLICY_CATALOG])
def test_parse_identifier_accepts_supported_policy_jurisdictions(
    jurisdiction,
):
    doc_id = '00000000-0000-0000-0000-000000000000'

    source, id_type, value = parse_identifier(f'policy:{jurisdiction}:{doc_id}')

    assert source == 'policy'
    assert id_type == 'doc_id'
    assert value == doc_id


def test_parse_identifier_accepts_display_case_identifiers():
    doc_id = '00000000-0000-0000-0000-000000000000'

    assert parse_identifier('arXiv:2501.01234') == (
        'arxiv',
        'id',
        '2501.01234',
    )
    assert parse_identifier(
        'DOI:https://doi.org/10.48550/arXiv.2411.01830'
    ) == (
        'doi',
        'doi',
        '10.48550/arXiv.2411.01830',
    )
    assert parse_identifier(f'Policy:US-CA:{doc_id}') == (
        'policy',
        'doc_id',
        doc_id,
    )


def test_parse_identifier_rejects_invalid_policy_uuid():
    with pytest.raises(ValueError):
        parse_identifier('policy:us-ca:not-a-uuid')


def test_parse_identifier_rejects_non_document_policy_entrypoints():
    doc_id = '00000000-0000-0000-0000-000000000000'

    with pytest.raises(ValueError):
        parse_identifier(f'policy_ca:doc_text_id:{doc_id}')
    with pytest.raises(ValueError):
        parse_identifier(f'policy_ca:chunk_id:{doc_id}')


def test_parse_identifier_accepts_pubmed_pmid():
    source, id_type, value = parse_identifier('PMID:25533501')

    assert source == 'pubmed'
    assert id_type == 'pmid'
    assert value == '25533501'


def test_parse_identifier_accepts_pubmed_pmcid():
    source, id_type, value = parse_identifier('PMCID:PMC10554290')

    assert source == 'pubmed'
    assert id_type == 'pmcid'
    assert value == '10554290'


def test_parse_identifier_rejects_legacy_pubmed_prefix():
    with pytest.raises(ValueError):
        parse_identifier('pubmed:PM25533501')


def test_parse_identifier_rejects_source_specific_doi():
    with pytest.raises(ValueError):
        parse_identifier('arxiv:doi:10.48550/arXiv.2411.01830')
    with pytest.raises(ValueError):
        parse_identifier('pubmed:doi:10.48550/arXiv.2411.01830')


def test_parse_identifier_accepts_source_agnostic_doi():
    source, id_type, value = parse_identifier(
        'doi:https://doi.org/10.48550/arXiv.2411.01830'
    )

    assert source == 'doi'
    assert id_type == 'doi'
    assert value == '10.48550/arXiv.2411.01830'


def test_normalize_doi_returns_first_clean_doi():
    assert normalize_doi(
        'https://doi.org/10.1007/JHEP02(2024)023, 10.9999/second'
    ) == '10.1007/JHEP02(2024)023'
    assert normalize_doi(
        'DOI:10.1016/j.physleta.2024.129306'
    ) == '10.1016/j.physleta.2024.129306'
    assert normalize_doi(
        '10.1002/andp.201000099; 10.1002/andp.201200739'
    ) == '10.1002/andp.201000099'
    assert normalize_doi(
        '10.1002/1521-3889(200211)11:10/11<717::AID-ANDP717>3.0.CO;2-6'
    ) == '10.1002/1521-3889(200211)11:10/11<717::AID-ANDP717>3.0.CO;2-6'
    assert normalize_doi('not a doi') == ''
