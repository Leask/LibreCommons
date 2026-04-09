import pytest
import requests
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from tests.api.conftest import log_httpie_command
from tests.api.utils import (
    request,
    api_path,
    root_path,
    meta_path,
    md_plain_path,
    md_json_path,
    gemini_token,
    invoke_mcp_tool,
    extract_message,
)

ARXIV_HASH = "4e79ffcc8642098af52e733594a267d57630a85ad8193a86e7317df575c2d807"
PUBMED_PMCID = "10554290"
ARXIV_IDENTIFIER = f"arxiv:hash:{ARXIV_HASH}"
PUBMED_PMC_IDENTIFIER = f"pubmed:pmcid:{PUBMED_PMCID}"
A2A_AGENT_CARD_PATH = AGENT_CARD_WELL_KNOWN_PATH


def _get_agent_card(api_server, port_key: str) -> dict:
    port = int(api_server.env[port_key])
    url = f"http://127.0.0.1:{port}{A2A_AGENT_CARD_PATH}"
    headers = {"Accept": "application/json"}
    log_httpie_command("GET", url, headers=headers)
    response = requests.get(url, headers=headers, timeout=30)
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    return response.json()


def test_robots_txt(api_server):
    response = request(api_server, "get", root_path("/robots.txt"))
    if response.status_code == 404:
        response = request(api_server, "get", api_path("/robots.txt"))
    assert response.status_code == 200, response.text
    body = response.text.strip()
    expected_lines = [
        "User-agent:",
        "Disallow: /",
        "Allow: /$",
        "Allow: /api",
        "Allow: /openapi.json",
        "Allow: /documents",
    ]
    for snippet in expected_lines:
        assert snippet in body
    assert "Sitemap: " in body


def test_sitemap_index(api_server):
    response = request(api_server, "get", root_path("/sitemap-index.xml"))
    assert response.status_code == 200, response.text
    text = response.text
    assert "<sitemapindex" in text
    assert "static.xml" in text
    assert "sitemaps/arxiv/index.xml" in text
    assert "sitemaps/pubmed/index.xml" in text


def test_static_sitemap(api_server):
    response = request(api_server, "get", root_path("/sitemaps/static.xml"))
    assert response.status_code == 200, response.text
    text = response.text
    assert "<urlset" in text
    assert "/docs" in text
    assert "/redoc" in text
    assert "/openapi.json" in text


def test_sitemap_arxiv_index(api_server):
    response = request(api_server, "get", root_path(
        "/sitemaps/arxiv/index.xml"))
    assert response.status_code == 200, response.text
    text = response.text
    assert "<sitemapindex" in text
    assert "sitemaps/arxiv/index.xml?prefix=" in text
    assert "prefix=0" not in text


def test_sitemap_arxiv_urls(api_server):
    # Get numeric ID from meta first
    meta_response = request(api_server, "get", meta_path(ARXIV_IDENTIFIER))
    assert meta_response.status_code == 200, meta_response.text
    paper_meta = meta_response.json().get("paper") or {}
    numeric_id = str(paper_meta.get("extended", {}).get("_id") or "")
    assert numeric_id and numeric_id.isdigit()

    response = request(
        api_server,
        "get",
        root_path("/sitemaps/arxiv/urls.xml"),
        params={"prefix": numeric_id},
    )
    assert response.status_code == 200, response.text
    text_lower = response.text.lower()
    assert "<urlset" in text_lower
    # The URL builder returns /documents/arxiv:hash:{hash}
    assert f"/documents/arxiv:hash:{ARXIV_HASH}".lower() in text_lower


def test_sitemap_pubmed_urls(api_server):
    # Get numeric ID and hash from meta
    meta_resp = request(api_server, "get", meta_path(PUBMED_PMC_IDENTIFIER))
    assert meta_resp.status_code == 200, meta_resp.text
    article_meta = meta_resp.json().get("paper", {})

    # If the article itself doesn't exist, we can't proceed.
    if not article_meta:
        pytest.skip("Could not retrieve article metadata.")

    article_uuid = article_meta.get("extended", {}).get("hash")
    article_numeric_id = str(article_meta.get("extended", {}).get("_id") or "")

    # We need a numeric ID to build the sitemap prefix.
    if not (article_numeric_id and article_numeric_id.isdigit()):
        pytest.skip("Article lacks a numeric ID; cannot fetch sitemap entry.")

    response = request(
        api_server,
        "get",
        root_path("/sitemaps/pubmed/urls.xml"),
        params={"prefix": article_numeric_id},
    )
    assert response.status_code == 200, response.text
    text_lower = response.text.lower()
    assert "<urlset" in text_lower

    # Only check for the UUID in the response if it exists on the article.
    if article_uuid:
        assert f"/documents/pubmed:hash:{article_uuid}".lower() in text_lower

    index_response = request(
        api_server,
        "get",
        root_path("/sitemaps/pubmed/index.xml"),
        params={"prefix": article_numeric_id},
    )
    assert index_response.status_code == 200, index_response.text
    index_text = index_response.text
    if "<urlset" in index_text:
        # Only check for the UUID in the response if it exists on the article.
        if article_uuid:
            assert f"/documents/pubmed:hash:{article_uuid}".lower(
            ) in index_text.lower()
    else:
        assert "<sitemapindex" in index_text
        assert f"/sitemaps/pubmed/urls.xml?prefix={article_numeric_id}" in index_text


def test_knowledge_cutoff(api_server):
    response = request(api_server, "get", api_path("/knowledge/cutoff"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data.get("arxiv_cutoff_date")
    assert data.get("pubmed_cutoff_date")
    assert "policy_ca_cutoff_date" in data


def test_arxiv_meta_by_hash(api_server):
    response = request(api_server, "get", meta_path(ARXIV_IDENTIFIER))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["paper"]["id"] == ARXIV_IDENTIFIER


def test_arxiv_markdown_plain(api_server):
    response = request(api_server, "get", md_plain_path(ARXIV_IDENTIFIER))
    assert response.status_code in (200, 302)
    if response.status_code == 200:
        assert response.text.strip()


def test_arxiv_markdown_json(api_server):
    response = request(api_server, "get", md_json_path(ARXIV_IDENTIFIER))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data.get("markdown")


def test_pubmed_article_meta(api_server):
    response = request(
        api_server,
        "get",
        meta_path(PUBMED_PMC_IDENTIFIER),
    )
    assert response.status_code == 200, response.text
    article = response.json().get("paper")
    if not article:
        pytest.skip(f"PubMed article PMCID {PUBMED_PMCID} not found.")
    # A non-empty title is a good enough signal that the article was found.
    assert isinstance(article.get("title"), str) and article.get("title")


def test_pubmed_markdown_plain(api_server):
    # We need to resolve the identifier to one that works for markdown if needed,
    # but PUBMED_PMC_IDENTIFIER should work if it's a valid ID.
    # However, the original test used `pubmed_article_by_pmcid.get("id")`.
    # Let's fetch meta first to be safe.
    meta_resp = request(api_server, "get", meta_path(PUBMED_PMC_IDENTIFIER))
    if meta_resp.status_code != 200:
        pytest.skip("PubMed article not found")

    article = meta_resp.json().get("paper", {})
    identifier = article.get("id") or PUBMED_PMC_IDENTIFIER

    response = request(api_server, "get", md_plain_path(identifier))
    assert response.status_code in (200, 302), response.text
    if response.status_code == 200:
        assert response.text.strip()


def test_pubmed_markdown_json(api_server):
    meta_resp = request(api_server, "get", meta_path(PUBMED_PMC_IDENTIFIER))
    if meta_resp.status_code != 200:
        pytest.skip("PubMed article not found")

    article = meta_resp.json().get("paper", {})
    identifier = article.get("id") or PUBMED_PMC_IDENTIFIER

    response = request(api_server, "get", md_json_path(identifier))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data.get("markdown")


def test_session_get_404(api_server):
    # Test getting a non-existent session
    response = request(api_server, "get", api_path(
        "/session/nonexistent-session-id"))
    assert response.status_code == 404


def test_arxiv_a2a_agent_card(api_server):
    api_server.reset_log_cursor()
    card = _get_agent_card(api_server, "API_A2A_SERVER_PORT")
    assert "arxiv" in card["name"].lower()
    assert card.get("capabilities", {}).get("streaming") is True


def test_api_preview_document(api_server):
    # Test preview API with redirect
    # We use allow_redirects=False to verify the 307/302 response directly
    response = request(
        api_server,
        "get",
        api_path(f"/preview/{ARXIV_IDENTIFIER}"),
        allow_redirects=False
    )
    assert response.status_code in (
        302, 307, 303), f"Expected redirect, got {response.status_code}: {response.text}"
    location = response.headers.get("location")
    assert location, "Location header missing"
    assert location.startswith("http"), f"Invalid location: {location}"
    # Verify it points to GCS or Fallback
    allowed_hosts = (
        "storage.googleapis.com",
        "commons-storage.ii.inc",
        "webstatics.ii.inc",
    )
    assert any(host in location for host in allowed_hosts), (
        f"Unexpected redirect location: {location}"
    )


def test_pubmed_a2a_agent_card(api_server):
    api_server.reset_log_cursor()
    card = _get_agent_card(api_server, "API_A2A_SERVER_PORT")
    assert "pubmed" in (card.get("description") or "").lower(
    ) or "pubmed" in card["name"].lower()
    assert card.get("capabilities", {}).get("streaming") is True


# --- MCP Basic Tests ---

@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_mcp_knowledge_cutoff(api_server):
    api_server.reset_log_cursor()
    result = await invoke_mcp_tool(
        api_server, "API_MCP_SERVER_PORT", "get_knowledge_cutoff", {}
    )
    if result.isError:
        message = extract_message(result)
        pytest.fail(f"MCP tool returned error: {message or result.content}")

    structured = result.structuredContent or {}
    assert "arxiv_cutoff_date" in structured
    assert "pubmed_cutoff_date" in structured
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"


@pytest.mark.anyio
async def test_mcp_markdown_json(api_server):
    api_server.reset_log_cursor()
    arguments = {"identifier": ARXIV_IDENTIFIER}
    result = await invoke_mcp_tool(
        api_server, "API_MCP_SERVER_PORT", "get_document_markdown", arguments
    )
    if result.isError:
        message = extract_message(result)
        pytest.fail(f"MCP tool returned error: {message or result.content}")

    structured = result.structuredContent or {}
    assert "markdown" in structured
    assert isinstance(structured["markdown"], str)
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"
