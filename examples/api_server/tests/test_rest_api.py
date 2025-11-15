import copy
from urllib.parse import quote

import pytest
import requests

from tests.conftest import log_httpie_command, full_refresh_enabled


ARXIV_HASH = "4e79ffcc8642098af52e733594a267d57630a85ad8193a86e7317df575c2d807"
PUBMED_PMCID = "10554290"
API_ROOT = "/api"
ARXIV_IDENTIFIER = f"arxiv:hash:{ARXIV_HASH}"
PUBMED_PMC_IDENTIFIER = f"pubmed:pmcid:{PUBMED_PMCID}"

BASE_ARXIV_QUERY_PAYLOAD = {
    "max_results": 20,
    "options": {
        "bm25_weight": 0.1,
        "refine_query": True,
        "refresh": False,
        "rerank": True,
        "search_type": "all",
        "vector_weight": 0.9,
        "categories": ["cs.LG"],
        "date_range_start": 202405,
        "date_range_end": 202505,
    },
    "query": "cuda",
}

BASE_PUBMED_QUERY_PAYLOAD = {
    "max_results": 10,
    "options": {
        "refine_query": True,
        "rerank": True,
        "refresh": False,
        "title_bm25_weight": 0.2,
        "abstract_bm25_weight": 0.1,
        "introduction_bm25_weight": 0.1,
        "abstract_vector_weight": 0.2,
        "introduction_vector_weight": 0.2,
        "reference_weight": 0.1,
        "date_weight": 0.1,
        "categories": ["Diabetes"],
        "date_range_start": 201901,
        "date_range_end": 202412,
    },
    "query": "latest GLP-1 receptor agonist studies",
}


def _build_arxiv_payload():
    payload = copy.deepcopy(BASE_ARXIV_QUERY_PAYLOAD)
    payload["options"]["refresh"] = full_refresh_enabled()
    return payload


def _build_pubmed_payload():
    payload = copy.deepcopy(BASE_PUBMED_QUERY_PAYLOAD)
    payload["options"]["refresh"] = full_refresh_enabled()
    return payload


def _api_path(path: str) -> str:
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{API_ROOT}{path}"


def _root_path(path: str) -> str:
    if not path.startswith("/"):
        path = f"/{path}"
    return path


def _encode_identifier(identifier: str) -> str:
    return quote(identifier, safe=":")


def _meta_path(identifier: str) -> str:
    return _api_path(f"/meta/{_encode_identifier(identifier)}")


def _md_plain_path(identifier: str) -> str:
    return _api_path(f"/markdown/plain/{_encode_identifier(identifier)}")


def _md_json_path(identifier: str) -> str:
    return _api_path(f"/markdown/json/{_encode_identifier(identifier)}")


def _arxiv_identifier_from_paper(paper: dict) -> str:
    hash_value = (paper.get("hash") or "").strip()
    if hash_value:
        return f"arxiv:hash:{hash_value}"
    paper_id = (paper.get("paper_id") or "").strip()
    if not paper_id:
        raise AssertionError("arXiv paper missing both hash and paper_id.")
    return f"arxiv:paper_id:{paper_id}"


def _pubmed_identifier_from_article(article: dict) -> str:
    for key in ("hash", "pmcid", "pmid", "doi"):
        value = (article.get(key) or "").strip()
        if value:
            return f"pubmed:{key}:{value}"
    article_id = str(article.get("article_id") or article.get("id") or "").strip()
    if article_id:
        return f"pubmed:id:{article_id}"
    raise AssertionError("PubMed article lacks identifier-compatible fields.")


def _gemini_token(api_server) -> str:
    token = (
        api_server.env.get("GEMINI_TOKEN")
        or api_server.env.get("GEMINI_API_KEY")
        or ""
    ).strip()
    if not token:
        pytest.skip("No GEMINI_TOKEN or GEMINI_API_KEY configured for HTTP tests.")
    return token


def _request(api_server, method: str, path: str, **kwargs) -> requests.Response:
    method_upper = method.upper()
    url = f"http://127.0.0.1:{api_server.port}{path}"
    params = kwargs.get("params")
    prepared = requests.Request(method_upper, url, params=params).prepare()
    json_body = kwargs.get("json")
    headers = {}
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    log_httpie_command(
        method_upper,
        prepared.url,
        headers=headers or None,
        json_body=json_body,
    )
    response = requests.request(method_upper, url, timeout=120, **kwargs)
    if response.status_code == 429:
        pytest.skip(f"Quota exceeded: {response.text}")
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors:\n" + "\n".join(warnings)
    return response


@pytest.fixture(scope="session")
def arxiv_data(api_server):
    token = _gemini_token(api_server)
    response = _request(
        api_server,
        "post",
        _api_path("/query/arxiv"),
        params={"gemini_token": token},
        json=_build_arxiv_payload(),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    papers = data.get("papers") or []
    if not papers:
        pytest.skip("arXiv query returned no papers; cannot run downstream tests.")
    return data


@pytest.fixture(scope="session")
def pubmed_data(api_server):
    token = _gemini_token(api_server)
    response = _request(
        api_server,
        "post",
        _api_path("/query/pubmed"),
        params={"gemini_token": token},
        json=_build_pubmed_payload(),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    articles = data.get("articles") or []
    if not articles:
        pytest.skip("PubMed query returned no articles; cannot run downstream tests.")
    return data


@pytest.fixture(scope="session")
def pubmed_article_by_pmcid(api_server):
    response = _request(
        api_server,
        "get",
        _meta_path(PUBMED_PMC_IDENTIFIER),
    )
    assert response.status_code == 200, response.text
    article = response.json().get("paper")
    if not article:
        pytest.skip(f"PubMed article PMCID {PUBMED_PMCID} not found.")
    return article


def test_arxiv_query(arxiv_data):
    assert "papers" in arxiv_data
    assert len(arxiv_data["papers"]) > 0


def test_arxiv_meta(api_server, arxiv_data):
    paper = arxiv_data["papers"][0]
    identifier = _arxiv_identifier_from_paper(paper)
    response = _request(
        api_server,
        "get",
        _meta_path(identifier),
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    paper_meta = payload["paper"]
    assert paper_meta["extended"]["paper_id"] == paper["paper_id"]


def test_arxiv_meta_by_hash(api_server, arxiv_data):
    response = _request(api_server, "get", _meta_path(ARXIV_IDENTIFIER))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["paper"]["id"] == ARXIV_IDENTIFIER


def test_knowledge_cutoff(api_server):
    response = _request(api_server, "get", _api_path("/knowledge/cutoff"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data.get("arxiv_cutoff_date")
    assert data.get("pubmed_cutoff_date")


def test_arxiv_markdown_plain(api_server, arxiv_data):
    response = _request(api_server, "get", _md_plain_path(ARXIV_IDENTIFIER))
    assert response.status_code in (200, 302)
    if response.status_code == 200:
        assert response.text.strip()


def test_arxiv_markdown_json(api_server, arxiv_data):
    response = _request(api_server, "get", _md_json_path(ARXIV_IDENTIFIER))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data.get("markdown")


def test_pubmed_query(pubmed_data):
    assert "articles" in pubmed_data
    assert len(pubmed_data["articles"]) > 0


def test_pubmed_article(pubmed_article_by_pmcid):
    assert pubmed_article_by_pmcid["pmcid"] == PUBMED_PMCID


def test_robots_txt(api_server):
    response = _request(api_server, "get", _root_path("/robots.txt"))
    if response.status_code == 404:
        response = _request(api_server, "get", _api_path("/robots.txt"))
    assert response.status_code == 200, response.text
    body = response.text.strip()
    expected_lines = [
        "User-agent:",
        "Disallow: /",
        "Allow: /$",
        "Allow: /api",
        "Allow: /openapi.json",
        "Allow: /paper/",
    ]
    for snippet in expected_lines:
        assert snippet in body
    assert "Sitemap: " in body


def test_sitemap_index(api_server):
    response = _request(api_server, "get", _root_path("/sitemap-index.xml"))
    assert response.status_code == 200, response.text
    text = response.text
    assert "<sitemapindex" in text
    assert "static.xml" in text
    assert "arxiv-md/index.xml" in text
    assert "arxiv-paper/index.xml" in text
    assert "pubmed-md/index.xml" in text


def test_sitemap_arxiv_index(api_server):
    response = _request(api_server, "get", _root_path("/sitemaps/arxiv-md/index.xml"))
    assert response.status_code == 200, response.text
    text = response.text
    assert "<sitemapindex" in text
    assert "sitemaps/arxiv-md/index.xml?prefix=" in text
    assert "prefix=0" not in text


def test_sitemap_arxiv_urls(api_server):
    meta_response = _request(api_server, "get", _meta_path(ARXIV_IDENTIFIER))
    assert meta_response.status_code == 200, meta_response.text
    paper_meta = meta_response.json().get("paper") or {}
    numeric_id = str(paper_meta.get("extended", {}).get("_id") or "")
    assert numeric_id and numeric_id.isdigit()
    response = _request(
        api_server,
        "get",
        _root_path("/sitemaps/arxiv-md/urls.xml"),
        params={"prefix": numeric_id},
    )
    assert response.status_code == 200, response.text
    text_lower = response.text.lower()
    assert "<urlset" in text_lower
    assert ARXIV_HASH.lower() in text_lower


def test_sitemap_arxiv_paper_urls(api_server, arxiv_data):
    paper = arxiv_data["papers"][0]
    paper_identifier = f"arxiv:paper_id:{paper['paper_id']}"
    meta_resp = _request(api_server, "get", _meta_path(paper_identifier))
    assert meta_resp.status_code == 200, meta_resp.text
    paper_meta = meta_resp.json().get("paper", {})
    numeric_id = str(paper_meta.get("extended", {}).get("_id") or "")
    assert numeric_id and numeric_id.isdigit()
    response = _request(
        api_server,
        "get",
        _root_path("/sitemaps/arxiv-paper/urls.xml"),
        params={"prefix": numeric_id},
    )
    assert response.status_code == 200, response.text
    text = response.text
    assert "<urlset" in text
    assert f"/paper/{paper['paper_id']}" in text

    index_response = _request(
        api_server,
        "get",
        _root_path("/sitemaps/arxiv-paper/index.xml"),
        params={"prefix": numeric_id},
    )
    assert index_response.status_code == 200, index_response.text
    index_text = index_response.text
    assert "<urlset" in index_text
    assert f"/paper/{paper['paper_id']}" in index_text


def test_sitemap_pubmed_urls(api_server, pubmed_article_by_pmcid):
    article_hash = pubmed_article_by_pmcid.get("extended", {}).get("hash")
    if not article_hash:
        pytest.skip("PubMed article lacks hash; cannot fetch sitemap entry.")
    article_numeric_id = str(pubmed_article_by_pmcid.get("extended", {}).get("_id") or "")
    assert article_numeric_id and article_numeric_id.isdigit()
    response = _request(
        api_server,
        "get",
        _root_path("/sitemaps/pubmed-md/urls.xml"),
        params={"prefix": article_numeric_id},
    )
    assert response.status_code == 200, response.text
    text_lower = response.text.lower()
    assert "<urlset" in text_lower
    assert article_hash.lower() in text_lower

    index_response = _request(
        api_server,
        "get",
        _root_path("/sitemaps/pubmed-md/index.xml"),
        params={"prefix": article_numeric_id},
    )
    assert index_response.status_code == 200, index_response.text
    index_text = index_response.text
    if "<urlset" in index_text:
        assert f"/api/pubmed/md/{article_hash.lower()}" in index_text
    else:
        assert "<sitemapindex" in index_text
        assert f"/sitemaps/pubmed-md/urls.xml?prefix={article_numeric_id}" in index_text


def test_pubmed_markdown_plain(api_server, pubmed_article_by_pmcid):
    identifier = pubmed_article_by_pmcid.get("id") or PUBMED_PMC_IDENTIFIER
    if not identifier:
        pytest.skip("PubMed article lacks hash; cannot fetch markdown.")
    response = _request(api_server, "get", _md_plain_path(identifier))
    assert response.status_code in (200, 302), response.text
    if response.status_code == 200:
        assert response.text.strip()


def test_pubmed_markdown_json(api_server, pubmed_article_by_pmcid):
    identifier = pubmed_article_by_pmcid.get("id") or PUBMED_PMC_IDENTIFIER
    if not identifier:
        pytest.skip("PubMed article lacks hash; cannot fetch markdown.")
    response = _request(api_server, "get", _md_json_path(identifier))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data.get("markdown")
