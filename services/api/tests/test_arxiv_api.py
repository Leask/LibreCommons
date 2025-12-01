import pytest
import asyncio
from lib._arxiv import get_arxiv_meta_by_api_id


def test_get_arxiv_meta_by_api_id():
    async def async_test():
        # Using a stable, well-known paper ID
        paper_id = "2312.05230"

        meta = await get_arxiv_meta_by_api_id(paper_id)

        assert meta is not None, "Metadata should not be None"

        # Verify essential fields
        # Note: pack_arxiv_meta puts paper_id in 'extended'
        assert meta['title'], "Title should not be empty"
        assert meta['abstract'], "Abstract should not be empty"
        assert len(meta['authors']) > 0, "Authors list should not be empty"
        assert meta['url_source'] == f"https://arxiv.org/abs/{paper_id}"

        # Verify that extended fields are correctly packed
        assert 'extended' in meta
        assert meta['extended']['paper_id'] == paper_id

        # Verify ID format and URLs for API-sourced items
        expected_id = f"arxiv:paper_id:{paper_id}"
        assert meta['id'] == expected_id
        assert meta['url_ii'].endswith(f"/documents/{expected_id}")
        assert meta['url_markdown'].endswith(
            f"/api/markdown/plain/{expected_id}")

        print(f"\nSuccessfully fetched meta for {paper_id}")
        print(meta)

    asyncio.run(async_test())


if __name__ == "__main__":
    test_get_arxiv_meta_by_api_id()
