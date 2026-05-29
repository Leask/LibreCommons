import inspect

import pytest
from pydantic import ValidationError

from api.service import (
    TextRequestArxiv,
    TextRequestGitHub,
    TextRequestPolicy,
    TextRequestPubMed,
)
from lib.arxiv import QueryConfigurationArxiv, query_arxiv
from lib.github_repo import QueryConfigurationGitHub, query_github_documents
from lib.policy import QueryConfigurationPolicy, query_policy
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

    first_policy = TextRequestPolicy(topic='overtime')
    second_policy = TextRequestPolicy(topic='overtime')
    first_policy.options.snippet_chars = 120
    assert second_policy.options.snippet_chars != 120
    first_github = TextRequestGitHub(topic='cuda docs')
    second_github = TextRequestGitHub(topic='cuda docs')
    first_github.options.repos.append('ii/docs')
    assert second_github.options.repos == []
    assert second_arxiv.options.refine_query is True
    assert second_pubmed.options.rerank is True
    assert second_policy.options.refine_query is True
    assert second_github.options.refine_query is True


def test_request_models_reject_legacy_query_key():
    with pytest.raises(ValidationError):
        TextRequestArxiv(query='cuda')


def test_query_configuration_defaults_are_database_first():
    assert QueryConfigurationArxiv().refine_query is False
    assert QueryConfigurationArxiv().rerank is False
    assert QueryConfigurationPubMed().refine_query is False
    assert QueryConfigurationPubMed().rerank is False
    assert QueryConfigurationPolicy().refine_query is False
    assert QueryConfigurationPolicy().rerank is False
    assert QueryConfigurationGitHub().refine_query is False
    assert QueryConfigurationGitHub().rerank is False


def test_query_functions_do_not_capture_mutable_default_configs():
    assert inspect.signature(query_arxiv).parameters['config'].default is None
    assert inspect.signature(query_pubmed).parameters['config'].default is None
    assert inspect.signature(query_policy).parameters['config'].default is None
    assert inspect.signature(query_github_documents).parameters['config'].default is None
