import pytest
import asyncio
from lib._arxiv import get_arxiv_meta_by_api_id
from lib._pubmed import get_pubmed_meta_by_api_id


def test_arxiv_api_fetch():
    async def async_test():
        # Using a stable, well-known paper ID
        arxiv_id = "2312.05230"
        print(f"Testing arXiv ID: {arxiv_id}")

        arxiv_meta = await get_arxiv_meta_by_api_id(arxiv_id)

        assert arxiv_meta is not None, "arXiv Metadata should not be None"

        # Verify essential fields
        assert arxiv_meta['title'], "arXiv Title should not be empty"
        assert arxiv_meta['abstract'], "arXiv Abstract should not be empty"
        assert len(arxiv_meta['authors']
                   ) > 0, "arXiv Authors list should not be empty"
        assert arxiv_meta['url_source'] == f"https://arxiv.org/abs/{arxiv_id}"

        # Verify that extended fields are correctly packed
        assert 'extended' in arxiv_meta
        assert arxiv_meta['extended']['paper_id'] == arxiv_id

        # Verify ID format and URLs for API-sourced items
        expected_arxiv_id = f"arxiv:paper_id:{arxiv_id}"
        assert arxiv_meta['id'] == expected_arxiv_id
        assert arxiv_meta['url_ii'].endswith(f"/documents/{expected_arxiv_id}")
        assert arxiv_meta['url_markdown'].endswith(
            f"/api/markdown/plain/{expected_arxiv_id}")

        print(f"✅ arXiv Success: {arxiv_meta['title'][:50]}...")
        print(arxiv_meta)

    asyncio.run(async_test())


def test_pubmed_api_fetch():
    async def async_test():
        # Using a stable, well-known PMID
        pmid = "25533501"
        print(f"\nTesting PubMed ID: {pmid}")

        pubmed_meta = await get_pubmed_meta_by_api_id(pmid)

        assert pubmed_meta is not None, "PubMed Metadata should not be None"

        # Verify essential fields
        assert pubmed_meta['title'], "PubMed Title should not be empty"
        assert pubmed_meta['abstract'], "PubMed Abstract should not be empty"
        assert len(pubmed_meta['authors']
                   ) > 0, "PubMed Authors list should not be empty"
        assert "nih.gov" in pubmed_meta['url_source']

        # Verify that extended fields are correctly packed
        assert 'extended' in pubmed_meta
        assert pubmed_meta['extended']['pmid'] == pmid

        # Verify ID format and URLs for API-sourced items
        expected_pubmed_id = f"pubmed:pmid:{pmid}"
        assert pubmed_meta['id'] == expected_pubmed_id
        assert pubmed_meta['url_ii'].endswith(
            f"/documents/{expected_pubmed_id}")
        assert pubmed_meta['url_markdown'].endswith(
            f"/api/markdown/plain/{expected_pubmed_id}")

        print(f"✅ PubMed Success: {pubmed_meta['title'][:50]}...")
        print(pubmed_meta)

    asyncio.run(async_test())


if __name__ == "__main__":
    test_arxiv_api_fetch()
    test_pubmed_api_fetch()
