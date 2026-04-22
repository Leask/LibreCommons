import inspect

from api.service import (
    TextRequestArxiv,
    TextRequestPolicyCA,
    TextRequestPubMed,
)
from lib.arxiv import QueryConfigurationArxiv, query_arxiv
from lib.policy_ca import QueryConfigurationPolicyCA, query_policy_ca
from lib.pubmed import QueryConfigurationPubMed, query_pubmed


def test_request_models_do_not_share_default_option_instances():
    first_arxiv = TextRequestArxiv(query='cuda')
    second_arxiv = TextRequestArxiv(query='cuda')
    first_arxiv.options.rerank = False
    assert second_arxiv.options.rerank is True

    first_pubmed = TextRequestPubMed(query='glp-1')
    second_pubmed = TextRequestPubMed(query='glp-1')
    first_pubmed.options.refresh = True
    assert second_pubmed.options.refresh is False

    first_policy = TextRequestPolicyCA(query='overtime')
    second_policy = TextRequestPolicyCA(query='overtime')
    first_policy.options.snippet_chars = 120
    assert second_policy.options.snippet_chars != 120
    assert second_arxiv.options.refine_query is True
    assert second_pubmed.options.rerank is True
    assert second_policy.options.refine_query is True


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
