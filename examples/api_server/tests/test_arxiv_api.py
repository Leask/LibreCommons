import pytest
import requests


QUERY_PAYLOAD = {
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


def test_arxiv_query_health(api_server):
    gemini_token = (
        api_server.env.get("GEMINI_TOKEN")
        or api_server.env.get("GEMINI_API_KEY")
        or ""
    ).strip()
    if not gemini_token:
        pytest.skip("No GEMINI_TOKEN or GEMINI_API_KEY configured for HTTP test.")

    url = f"http://127.0.0.1:{api_server.port}/api/arxiv/query"
    response = requests.post(
        url,
        params={"gemini_token": gemini_token},
        json=QUERY_PAYLOAD,
        timeout=120,
    )

    assert response.status_code == 200, response.text

    data = response.json()
    assert isinstance(data, dict)
    assert "papers" in data or "results" in data

    logs = api_server.logs()
    undesirable = [
        line
        for line in logs.splitlines()
        if "WARNING" in line or "ERROR" in line
    ]
    assert not undesirable, f"Server emitted warnings/errors:\n{chr(10).join(undesirable)}"
