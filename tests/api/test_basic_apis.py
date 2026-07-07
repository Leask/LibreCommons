import pytest
import requests
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from tests.api.conftest import log_httpie_command
from tests.api.utils import (
    a2a_path,
    request,
    api_path,
    root_path,
    meta_path,
    md_plain_path,
    md_json_path,
    llm_api_key,
    invoke_mcp_tool,
    extract_message,
)

pytestmark = pytest.mark.e2e


ARXIV_ID = "2411.01830"
ARXIV_DOI_ID = "2311.03749"
ARXIV_DOI = "10.1109/ACCESS.2023.3329364"
SHARED_DOI = "10.1126/sciadv.adr0716"
PUBMED_PMCID = "10554290"
ARXIV_IDENTIFIER = f"arXiv:{ARXIV_ID}"
ARXIV_DOI_IDENTIFIER = f"DOI:{ARXIV_DOI}"
SHARED_DOI_IDENTIFIER = f"DOI:{SHARED_DOI}"
PUBMED_PMC_IDENTIFIER = f"PMCID:PMC{PUBMED_PMCID}"
A2A_AGENT_CARD_PATH = AGENT_CARD_WELL_KNOWN_PATH


def _get_agent_card(api_server) -> dict:
    url = f"http://127.0.0.1:{api_server.port}{a2a_path(A2A_AGENT_CARD_PATH)}"
    headers = {"Accept": "application/json"}
    log_httpie_command("GET", url, headers=headers)
    response = requests.get(url, headers=headers, timeout=30)
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    return response.json()


def _parse_publish_date_parts(publish_date: str) -> tuple[int, int, int]:
    parts = str(publish_date or '').split('-')
    if len(parts) < 3:
        raise ValueError(f'Invalid publish_date: {publish_date}')
    year = int(parts[0])
    month = int(parts[1])
    day = int(parts[2])
    return year, month, day


def _extract_sitemap_locs(xml_text: str) -> list[str]:
    root = ET.fromstring(xml_text)
    ns = {'sm': 'http://www.sitemaps.org/schemas/sitemap/0.9'}
    return [
        element.text or ''
        for element in root.findall('.//sm:loc', ns)
        if element.text
    ]


def _assert_document_in_sitemap_pages(
    api_server,
    page_urls: list[str],
    expected_path_fragment: str,
):
    expected = expected_path_fragment.lower()
    for page_url in page_urls:
        parsed = urlsplit(page_url)
        request_path = parsed.path or page_url
        if parsed.query:
            request_path = f'{request_path}?{parsed.query}'
        response = request(api_server, "get", request_path)
        assert response.status_code == 200, response.text
        text_lower = response.text.lower()
        assert "<urlset" in text_lower
        if expected in text_lower:
            warnings = api_server.drain_warnings()
            assert not warnings, (
                f"API server warnings/errors: {'; '.join(warnings)}"
            )
            return
    warnings = api_server.drain_warnings()
    assert not warnings, f"API server warnings/errors: {'; '.join(warnings)}"
    raise AssertionError(f'{expected_path_fragment} not found in sitemap pages')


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
    assert "sitemaps/policy_ca/index.xml" in text
    assert "sitemaps/policy_tx/index.xml" in text
    assert "sitemaps/policy_wa/index.xml" in text


def test_static_sitemap(api_server):
    response = request(api_server, "get", root_path("/sitemaps/static.xml"))
    assert response.status_code == 200, response.text
    text = response.text
    assert "<urlset" in text
    assert "/docs" in text
    assert "/redoc" in text
    assert "/openapi.json" in text


def test_sitemap_arxiv_index(api_server):
    meta_response = request(api_server, "get", meta_path(ARXIV_IDENTIFIER))
    assert meta_response.status_code == 200, meta_response.text
    paper_meta = meta_response.json().get("paper") or {}
    publish_date = paper_meta.get("publish_date") or ""
    year, _, _ = _parse_publish_date_parts(publish_date)

    response = request(api_server, "get", root_path("/sitemaps/arxiv/index.xml"))
    assert response.status_code == 200, response.text
    text = response.text
    assert "<sitemapindex" in text
    assert f"/sitemaps/arxiv/{year}/index.xml" in text

    year_response = request(
        api_server,
        "get",
        root_path(f"/sitemaps/arxiv/{year}/index.xml"),
    )
    assert year_response.status_code == 200, year_response.text
    assert f"/sitemaps/arxiv/{year}/11/index.xml" in year_response.text


def test_sitemap_arxiv_urls(api_server):
    meta_response = request(api_server, "get", meta_path(ARXIV_IDENTIFIER))
    assert meta_response.status_code == 200, meta_response.text
    paper_meta = meta_response.json().get("paper") or {}
    arxiv_id = str(paper_meta.get("id") or "").removeprefix("arXiv:")
    publish_date = paper_meta.get("publish_date") or ""
    assert arxiv_id == ARXIV_ID
    year, month, day = _parse_publish_date_parts(publish_date)

    day_index = request(
        api_server,
        "get",
        root_path(f"/sitemaps/arxiv/{year}/{month:02d}/{day:02d}/index.xml"),
    )
    assert day_index.status_code == 200, day_index.text
    page_urls = _extract_sitemap_locs(day_index.text)
    assert page_urls
    assert any(
        url.endswith(f"/sitemaps/arxiv/{year}/{month:02d}/{day:02d}/1.xml")
        for url in page_urls
    )
    _assert_document_in_sitemap_pages(
        api_server,
        page_urls,
        f"/documents/arXiv:{ARXIV_ID}",
    )


def test_sitemap_pubmed_urls(api_server):
    # Get PMCID from meta.
    meta_resp = request(api_server, "get", meta_path(PUBMED_PMC_IDENTIFIER))
    assert meta_resp.status_code == 200, meta_resp.text
    article_meta = meta_resp.json().get("paper", {})

    # If the article itself doesn't exist, we can't proceed.
    if not article_meta:
        pytest.skip("Could not retrieve article metadata.")

    publish_date = article_meta.get("publish_date") or ""
    if not publish_date:
        pytest.skip("Article lacks publish date; cannot fetch sitemap entry.")
    year, month, day = _parse_publish_date_parts(publish_date)

    index_response = request(
        api_server,
        "get",
        root_path(f"/sitemaps/pubmed/{year}/{month:02d}/{day:02d}/index.xml"),
    )
    assert index_response.status_code == 200, index_response.text
    index_text = index_response.text
    assert "<sitemapindex" in index_text
    page_urls = _extract_sitemap_locs(index_text)
    assert page_urls
    assert any(
        url.endswith(f"/sitemaps/pubmed/{year}/{month:02d}/{day:02d}/1.xml")
        for url in page_urls
    )
    _assert_document_in_sitemap_pages(
        api_server,
        page_urls,
        f"/documents/PMCID:PMC{PUBMED_PMCID}",
    )

    year_response = request(
        api_server,
        "get",
        root_path(f"/sitemaps/pubmed/{year}/index.xml"),
    )
    assert year_response.status_code == 200, year_response.text


def test_knowledge_cutoff(api_server):
    response = request(api_server, "get", api_path("/knowledge/cutoff"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data.get("arxiv_cutoff_date")
    assert data.get("pubmed_cutoff_date")
    assert "policy_ca_cutoff_date" in data
    assert "policy_tx_cutoff_date" in data
    assert "policy_wa_cutoff_date" in data


def test_arxiv_meta_by_id(api_server):
    response = request(api_server, "get", meta_path(ARXIV_IDENTIFIER))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["paper"]["id"] == ARXIV_IDENTIFIER


def test_arxiv_meta_by_doi(api_server):
    response = request(api_server, "get", meta_path(ARXIV_DOI_IDENTIFIER))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["paper"]["id"] == f"arXiv:{ARXIV_DOI_ID}"
    assert payload["paper"]["doi"] == ARXIV_DOI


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


def test_source_agnostic_doi_article_meta(api_server):
    response = request(api_server, "get", meta_path(SHARED_DOI_IDENTIFIER))
    assert response.status_code == 200, response.text

    article = response.json().get("paper")
    assert article["id"] == "arXiv:2405.20938"
    assert article["doi"] == SHARED_DOI
    assert article["extended"]["pubmed_id"] == "PMCID:PMC11606433"
    assert article["extended"]["reference_count"] >= 79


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
    card = _get_agent_card(api_server)
    assert "arxiv" in card["name"].lower()
    assert card.get("capabilities", {}).get("streaming") is True
    assert card.get("defaultInputModes") == ["text/plain"]
    assert card.get("defaultOutputModes") == ["text/plain"]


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
    # Verify it points to S3-compatible storage or fallback
    allowed_hosts = (
        "commons-document-cache.iiapp.dev",
        "commons-storage.ii.inc",
        ".s3.amazonaws.com",
        "webstatics.ii.inc",
    )
    assert any(host in location for host in allowed_hosts), (
        f"Unexpected redirect location: {location}"
    )
    if "webstatics.ii.inc" not in location:
        assert "/index.png" in location, location
        assert "public/image_cache" not in location, location


def test_pubmed_a2a_agent_card(api_server):
    api_server.reset_log_cursor()
    card = _get_agent_card(api_server)
    assert "pubmed" in (card.get("description") or "").lower(
    ) or "pubmed" in card["name"].lower()
    assert card.get("capabilities", {}).get("streaming") is True
    assert card.get("defaultInputModes") == ["text/plain"]
    assert card.get("defaultOutputModes") == ["text/plain"]


# --- MCP Basic Tests ---

@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_mcp_knowledge_cutoff(api_server):
    api_server.reset_log_cursor()
    result = await invoke_mcp_tool(
        api_server, "get_knowledge_cutoff", {}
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
        api_server, "get_document_markdown", arguments
    )
    if result.isError:
        message = extract_message(result)
        pytest.fail(f"MCP tool returned error: {message or result.content}")

    structured = result.structuredContent or {}
    assert "markdown" in structured
    assert isinstance(structured["markdown"], str)
    assert structured.get("_context", {}).get("profile") == "compact"
    assert isinstance(structured.get("start_char"), int)
    assert isinstance(structured.get("end_char"), int)
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"
