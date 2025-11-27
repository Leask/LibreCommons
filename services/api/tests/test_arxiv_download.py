from lib._arxiv import download_arxiv_pdf, build_gcs_url
import pytest
from unittest.mock import patch, AsyncMock
import sys
import os
import httpx
import tempfile
import asyncio

# Ensure we can import from lib
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))


@pytest.mark.asyncio
async def test_build_gcs_url():
    # Test new style ID
    url = build_gcs_url('2507.00002', 'v1')
    # Expecting https://storage.googleapis.com/arxiv-dataset/arxiv/pdf/2507/2507.00002v1.pdf
    assert 'https://storage.googleapis.com/arxiv-dataset/arxiv/pdf/2507/2507.00002v1.pdf' == url

    # Test old style ID
    url = build_gcs_url('astro-ph/9901001', 'v1')
    # Expecting https://storage.googleapis.com/arxiv-dataset/arxiv/astro-ph/pdf/9901/9901001v1.pdf
    assert 'https://storage.googleapis.com/arxiv-dataset/arxiv/astro-ph/pdf/9901/9901001v1.pdf' == url


@pytest.mark.asyncio
async def test_real_download_save_artifacts():
    """
    Integration test to download real PDFs and save them to /tmp for verification.
    Uses a patched download function to ensure bytes are returned.
    """

    # Create a temporary directory in /tmp
    base_tmp_dir = "/tmp"
    test_dir = os.path.join(base_tmp_dir, "arxiv_test_downloads")
    os.makedirs(test_dir, exist_ok=True)
    print(f"\n[TEST] Saving downloaded PDFs to: {test_dir}")

    # List of papers to test
    # 1. Old style ID (likely in GCS)
    # 2. New style ID (likely in GCS)
    # 3. ID that might fallback to arXiv (e.g. very new or random)
    test_cases = [
        ("astro-ph/9901001", ["v1"]),  # Old style (GCS)
        # Attention Is All You Need (New style, GCS)
        ("1706.03762", ["v1"]),
        ("2507.00002", ["v1", "v2"]),  # User provided example (GCS)
        ("2511.00001", ["v1"]),       # Recent paper (Fallback to arXiv)
    ]

    # We need to spy on the download to know source, but since we are patching it,
    # we can just wrap our download_bytes and record the URL.

    # Actually, now that lib.shared.download supports bytes, we can use the real function.
    # But we still want to know WHICH URL was successful to verify source.
    # download_arxiv_pdf doesn't return the source URL, only content.
    # So we still need to spy on 'download' to see which URL was called.

    download_log = []

    # Original download is imported as 'download' in _arxiv.py
    # We want to spy on it.

    from lib.shared import download as real_download

    async def spy_download(url: str, timeout: float = 30.0):
        try:
            # Call the REAL download function
            content = await real_download(url, timeout)
            if content:
                download_log.append((url, True))
            return content
        except Exception as e:
            download_log.append((url, False))
            # Don't re-raise if you want to allow fallback?
            # Wait, download_arxiv_pdf catches exceptions.
            raise e

    with patch('lib._arxiv.download', side_effect=spy_download):
        for paper_id, versions in test_cases:
            print(f"\nProcessing {paper_id}...")
            download_log.clear()

            try:
                content = await download_arxiv_pdf(paper_id, versions)

                if content:
                    # Determine source from log
                    # The last successful download is the source
                    successful_urls = [
                        u for u, success in download_log if success]
                    if not successful_urls:
                        print(
                            f"  WARNING: Content returned but no successful URL logged?")
                        source = "unknown"
                    else:
                        last_url = successful_urls[-1]
                        if "storage.googleapis.com" in last_url:
                            source = "gcs"
                        elif "arxiv.org" in last_url:
                            source = "arxiv"
                        else:
                            source = "other"

                    filename = f"{paper_id.replace('/', '_')}_{source}.pdf"
                    filepath = os.path.join(test_dir, filename)

                    with open(filepath, "wb") as f:
                        f.write(content)
                    print(f"  Saved to {filepath}")
                else:
                    print(f"  Failed to download {paper_id}")
            except Exception as e:
                print(f"  Error processing {paper_id}: {e}")

    print(f"\n[TEST] Verification complete. Check files in {test_dir}")
