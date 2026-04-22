import pytest
import asyncio
from lib.arxiv import get_arxiv_paper_info_by_id
from lib.pubmed import get_pubmed_article_info_by_id


def test_arxiv_api_fetch():
    async def async_test():
        # Using a stable, well-known paper ID
        arxiv_id = "2512.01863"
        print(f"Testing arXiv ID: {arxiv_id}")

        arxiv_meta = await get_arxiv_paper_info_by_id(f"arxiv:{arxiv_id}")

        assert arxiv_meta is not None, "arXiv Metadata should not be None"

        # Verify essential fields
        assert arxiv_meta['title'], "arXiv Title should not be empty"
        assert arxiv_meta['abstract'], "arXiv Abstract should not be empty"
        assert len(arxiv_meta['authors']
                   ) > 0, "arXiv Authors list should not be empty"
        assert arxiv_meta['url_source'] == f"https://arxiv.org/abs/{arxiv_id}"

        # Verify that extended fields are correctly packed
        assert 'extended' in arxiv_meta
        assert arxiv_meta['extended']['id'] == arxiv_id

        # Verify ID format and URLs for API-sourced items
        expected_arxiv_id = f"arxiv:{arxiv_id}"
        assert arxiv_meta['id'] == expected_arxiv_id
        assert arxiv_meta['url_ii'].endswith(f"/documents/{expected_arxiv_id}")
        assert arxiv_meta['url_markdown'].endswith(
            f"/api/markdown/plain/{expected_arxiv_id}")

        print(f"✅ arXiv Success: {arxiv_meta['title'][:50]}...")
        print(arxiv_meta)

    asyncio.run(async_test())


def test_pubmed_api_fetch():
    async def async_test():
        # --- Test 1: Using PM-backed PubMed ID ---
        pmid = "25533501"
        print(f"\nTesting PubMed ID: {pmid}")

        pubmed_meta = await get_pubmed_article_info_by_id(f"pubmed:PM{pmid}")

        assert pubmed_meta is not None, "PubMed Metadata (PMID) should not be None"
        assert pubmed_meta['title'], "PubMed Title should not be empty"
        assert pubmed_meta['abstract'], "PubMed Abstract should not be empty"
        assert len(pubmed_meta['authors']
                   ) > 0, "PubMed Authors list should not be empty"
        assert "nih.gov" in pubmed_meta['url_source']
        assert pubmed_meta['extended']['pmid'] == pmid

        # Verify ID format and URLs for API-sourced items
        expected_pubmed_ids = {
            "pubmed:PMC4299949",
            f"pubmed:PM{pmid}",
        }
        assert pubmed_meta['id'] in expected_pubmed_ids
        assert pubmed_meta['url_ii'].endswith(
            f"/documents/{pubmed_meta['id']}")
        assert pubmed_meta['url_markdown'].endswith(
            f"/api/markdown/plain/{pubmed_meta['id']}")

        print(f"✅ PubMed (PM) Success: {pubmed_meta['title'][:50]}...")
        print(pubmed_meta)

        # --- Test 2: Using PMCID ---
        # PMCID: PMC13901 (PMID: 11250746) - A classic
        # Or let's use a known one.
        # PMID 25533501 -> PMC4299949 (Wait, let me double check via resolving logic or just use a known pair)
        # Let's use PMCID for the same paper if we can, or another one.
        # PMC4299949 corresponds to PMID 25533501

        pmcid = "4299949"
        print(f"\nTesting PubMed PMCID: {pmcid}")
        unified_pmcid = f"pubmed:PMC{pmcid}"
        pubmed_meta_pmc = await get_pubmed_article_info_by_id(unified_pmcid)

        assert pubmed_meta_pmc is not None, "PubMed Metadata (PMCID) should not be None"
        assert pubmed_meta_pmc['title']

        # Verify the returned ID matches the requested PMCID format
        assert pubmed_meta_pmc['id'] == unified_pmcid
        assert pubmed_meta_pmc['url_ii'].endswith(
            f"/documents/{unified_pmcid}")

        print(
            f"✅ PubMed (PMCID) Success: Resolved to PMID {pubmed_meta_pmc['extended']['pmid']}")
        print(pubmed_meta_pmc)

        pubmed_meta_pm = await get_pubmed_article_info_by_id(f"pubmed:PM{pmid}")
        assert pubmed_meta_pm is not None
        assert pubmed_meta_pm['id'] == pubmed_meta['id']

    asyncio.run(async_test())


def test_arxiv_api_fetch_by_doi():
    async def async_test():
        doi = '10.1109/ACCESS.2023.3329364'

        arxiv_meta = await get_arxiv_paper_info_by_id(f'arxiv:doi:{doi}')

        assert arxiv_meta is not None
        assert arxiv_meta['id'] == 'arxiv:2311.03749'
        assert arxiv_meta['doi'] == doi

    asyncio.run(async_test())


def test_arxiv_batch_ids():
    async def async_test():
        ids = [
            "2411.01830", "2501.01234", "2104.09824",
            "hep-th/9901001", "9108001",
        ]

        print(f"\nTesting batch of {len(ids)} arXiv IDs...")

        success_count = 0
        failure_count = 0

        for paper_id in ids:
            unified_id = f"arxiv:{paper_id}"
            try:
                print(f"Fetching {unified_id}...")
                meta = await get_arxiv_paper_info_by_id(unified_id)

                if meta:
                    print(
                        f"✅ Success: {unified_id} -> {meta.get('title', 'No Title')[:50]}...")
                    success_count += 1
                else:
                    print(f"❌ Failed: {unified_id} (Returned None)")
                    failure_count += 1
            except Exception as e:
                print(f"❌ Error: {unified_id} -> {e}")
                failure_count += 1

        print(
            f"\nBatch Test Complete. Success: {success_count}, Failures: {failure_count}")
        # We don't assert failure_count == 0 as per user request, just reporting.

    asyncio.run(async_test())


if __name__ == "__main__":
    test_arxiv_api_fetch()
    test_pubmed_api_fetch()
    test_arxiv_batch_ids()
