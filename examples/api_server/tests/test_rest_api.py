import copy

import pytest
import requests

from tests.conftest import log_httpie_command, full_refresh_enabled


ARXIV_HASH = "4e79ffcc8642098af52e733594a267d57630a85ad8193a86e7317df575c2d807"
PUBMED_PMCID = "10554290"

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
        "/api/arxiv/query",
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
        "/api/pubmed/query",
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
        f"/api/pubmed/article/{PUBMED_PMCID}",
        params={"identifier_type": "pmcid"},
    )
    assert response.status_code == 200, response.text
    article = response.json().get("article")
    if not article:
        pytest.skip(f"PubMed article PMCID {PUBMED_PMCID} not found.")
    return article


def test_arxiv_query(arxiv_data):
    assert "papers" in arxiv_data
    assert len(arxiv_data["papers"]) > 0


def test_arxiv_meta(api_server, arxiv_data):
    paper = arxiv_data["papers"][0]
    paper_id = paper["paper_id"]
    response = _request(
        api_server,
        "get",
        f"/api/arxiv/meta/{paper_id}",
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["paper"]["paper_id"] == paper_id


def test_arxiv_meta_by_hash(api_server, arxiv_data):
    response = _request(api_server, "get", f"/api/arxiv/meta/{ARXIV_HASH}")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["paper"]["hash"] == ARXIV_HASH


def test_arxiv_knowledge_cutoff(api_server):
    response = _request(api_server, "get", "/api/arxiv/knowledge_cutoff")
    assert response.status_code == 200, response.text
    data = response.json()
    assert "cutoff_date" in data


def test_arxiv_markdown_plain(api_server, arxiv_data):
    response = _request(api_server, "get", f"/api/arxiv/md/{ARXIV_HASH}")
    assert response.status_code in (200, 302)
    if response.status_code == 200:
        assert response.text.strip()


def test_arxiv_markdown_json(api_server, arxiv_data):
    response = _request(
        api_server, "get", f"/api/arxiv/markdown/{ARXIV_HASH}"
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data.get("markdown")


def test_pubmed_query(pubmed_data):
    assert "articles" in pubmed_data
    assert len(pubmed_data["articles"]) > 0


def test_pubmed_article(pubmed_article_by_pmcid):
    assert pubmed_article_by_pmcid["pmcid"] == PUBMED_PMCID


def test_robots_txt(api_server):
    response = _request(api_server, "get", "/robots.txt")
    if response.status_code == 404:
        response = _request(api_server, "get", "/api/robots.txt")
    assert response.status_code == 200, response.text
    body = response.text.strip()
    assert "User-agent:" in body
    assert "Disallow: /" in body
    assert "Allow: /$" in body
    assert "Allow: /docs" in body
    assert "Allow: /redoc" in body
    assert "Allow: /openapi.json" in body
    assert "Allow: /api/pubmed/md/" in body
    assert "Allow: /api/arxiv/md/" in body
    assert "Allow: /paper/" in body
    assert "Sitemap: " in body


def test_sitemap_index(api_server):
    response = _request(api_server, "get", "/api/sitemap-index.xml")
    assert response.status_code == 200, response.text
    text = response.text
    assert "<sitemapindex" in text
    assert "static.xml" in text
    assert "arxiv-md/index.xml" in text
    assert "arxiv-paper/index.xml" in text
    assert "pubmed-md/index.xml" in text


def test_sitemap_arxiv_index(api_server):
    response = _request(api_server, "get", "/api/sitemaps/arxiv-md/index.xml")
    assert response.status_code == 200, response.text
    text = response.text
    assert "<sitemapindex" in text
    assert "sitemaps/arxiv-md/index.xml?prefix=" in text


def test_sitemap_arxiv_urls(api_server):
    meta_response = _request(api_server, "get", f"/api/arxiv/meta/{ARXIV_HASH}")
    assert meta_response.status_code == 200, meta_response.text
    paper_meta = meta_response.json().get("paper") or {}
    numeric_id = str(paper_meta.get("id"))
    assert numeric_id and numeric_id.isdigit()
    response = _request(
        api_server,
        "get",
        "/api/sitemaps/arxiv-md/urls.xml",
        params={"prefix": numeric_id},
    )
    assert response.status_code == 200, response.text
    text = response.text
    assert "<urlset" in text
    assert f"/api/arxiv/md/{ARXIV_HASH.lower()}" in text


def test_sitemap_arxiv_paper_urls(api_server, arxiv_data):
    paper = arxiv_data["papers"][0]
    paper_id = paper["paper_id"]
    meta_resp = _request(api_server, "get", f"/api/arxiv/meta/{paper_id}")
    assert meta_resp.status_code == 200, meta_resp.text
    paper_meta = meta_resp.json().get("paper", {})
    numeric_id = str(paper_meta.get("id"))
    assert numeric_id and numeric_id.isdigit()
    response = _request(
        api_server,
        "get",
        "/api/sitemaps/arxiv-paper/urls.xml",
        params={"prefix": numeric_id},
    )
    assert response.status_code == 200, response.text
    text = response.text
    assert "<urlset" in text
    assert f"/paper/{paper['paper_id']}" in text

    index_response = _request(
        api_server,
        "get",
        "/api/sitemaps/arxiv-paper/index.xml",
        params={"prefix": numeric_id},
    )
    assert index_response.status_code == 200, index_response.text
    index_text = index_response.text
    assert "<urlset" in index_text
    assert f"/paper/{paper['paper_id']}" in index_text


def test_sitemap_pubmed_urls(api_server, pubmed_article_by_pmcid):
    article_hash = pubmed_article_by_pmcid.get("hash")
    if not article_hash:
        pytest.skip("PubMed article lacks hash; cannot fetch sitemap entry.")
    article_numeric_id = pubmed_article_by_pmcid.get("article_id") or pubmed_article_by_pmcid.get("id")
    article_numeric_id = str(article_numeric_id) if article_numeric_id is not None else ""
    assert article_numeric_id and article_numeric_id.isdigit()
    response = _request(
        api_server,
        "get",
        "/api/sitemaps/pubmed-md/urls.xml",
        params={"prefix": article_numeric_id},
    )
    assert response.status_code == 200, response.text
    text = response.text
    assert "<urlset" in text
    assert f"/api/pubmed/md/{article_hash.lower()}" in text

    index_response = _request(
        api_server,
        "get",
        "/api/sitemaps/pubmed-md/index.xml",
        params={"prefix": article_numeric_id},
    )
    assert index_response.status_code == 200, index_response.text
    index_text = index_response.text
    if "<urlset" in index_text:
        assert f"/api/pubmed/md/{article_hash.lower()}" in index_text
    else:
        assert "<sitemapindex" in index_text
        assert f"/sitemaps/pubmed-md/urls.xml?prefix={article_numeric_id}" in index_text


def test_pubmed_knowledge_cutoff(api_server):
    response = _request(api_server, "get", "/api/pubmed/knowledge_cutoff")
    assert response.status_code == 200, response.text
    data = response.json()
    assert "cutoff_date" in data


def test_pubmed_markdown_plain(api_server, pubmed_article_by_pmcid):
    article_hash = pubmed_article_by_pmcid.get("hash")
    if not article_hash:
        pytest.skip("PubMed article lacks hash; cannot fetch markdown.")
    response = _request(api_server, "get", f"/api/pubmed/md/{article_hash}")
    assert response.status_code == 200, response.text
    assert response.text.strip()


def test_pubmed_markdown_json(api_server, pubmed_article_by_pmcid):
    article_hash = pubmed_article_by_pmcid.get("hash")
    if not article_hash:
        pytest.skip("PubMed article lacks hash; cannot fetch markdown.")
    response = _request(api_server, "get", f"/api/pubmed/markdown/{article_hash}")
    assert response.status_code == 200, response.text
    assert response.text.strip()
