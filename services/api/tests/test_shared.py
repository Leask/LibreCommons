import os
import pytest
import asyncio
from PIL import Image
from lib.iic_agent import get_preview_by_id


def test_get_preview_by_id():
    async def async_test():
        # Using a stable, well-known paper ID
        arxiv_id = "arxiv:paper_id:2512.01863"
        print(f"Testing ID: {arxiv_id}")

        path = await get_preview_by_id(arxiv_id)

        print(f"Generated preview at: {path}")

        assert path is not None
        if path.startswith("http"):
            print("✅ Returned GCS URL")
        else:
            print("⚠️ Returned local path (GCS not configured?)")
            assert os.path.exists(path)
            assert path.endswith(".png")

            # Check image dimensions if local
            with Image.open(path) as img:
                assert img.size == (1200, 628)

    asyncio.run(async_test())


if __name__ == "__main__":
    test_get_preview_by_id()
