import inspect

import pytest
from pydantic import ValidationError

from api.service import (
    TextRequestArxiv,
    TextRequestPolicyCA,
    TextRequestPubMed,
)
from lib.arxiv import QueryConfigurationArxiv, query_arxiv
from lib.policy_ca import QueryConfigurationPolicyCA, query_policy_ca
from lib.pubmed import QueryConfigurationPubMed, query_pubmed


def test_request_models_do_not_share_default_option_instances():
    first_arxiv = TextRequestArxiv(topic='cuda')
    second_arxiv = TextRequestArxiv(topic='cuda')
    first_arxiv.options.rerank = False
    assert second_arxiv.options.rerank is True

    first_pubmed = TextRequestPubMed(topic='glp-1')
    second_pubmed = TextRequestPubMed(topic='glp-1')
    first_pubmed.options.refresh = True
    assert second_pubmed.options.refresh is False

    first_policy = TextRequestPolicyCA(topic='overtime')
    second_policy = TextRequestPolicyCA(topic='overtime')
    first_policy.options.snippet_chars = 120
    assert second_policy.options.snippet_chars != 120
    assert second_arxiv.options.refine_query is True
    assert second_pubmed.options.rerank is True
    assert second_policy.options.refine_query is True


def test_request_models_reject_legacy_query_key():
    with pytest.raises(ValidationError):
        TextRequestArxiv(query='cuda')


def test_query_configuration_defaults_are_database_first():
    assert QueryConfigurationArxiv().refine_query is False
    assert QueryConfigurationArxiv().rerank is False
    assert QueryConfigurationPubMed().refine_query is False
    assert QueryConfigurationPubMed().rerank is False
    assert QueryConfigurationPolicyCA().refine_query is False
    assert QueryConfigurationPolicyCA().rerank is False


def test_query_functions_do_not_capture_mutable_default_configs():
    assert inspect.signature(query_arxiv).parameters['config'].default is None
    assert inspect.signature(query_pubmed).parameters['config'].default is None
    assert inspect.signature(query_policy_ca).parameters['config'].default is None
