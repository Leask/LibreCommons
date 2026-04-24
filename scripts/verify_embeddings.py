# isort: skip_file
# ruff: noqa: I001
# flake8: noqa
# pylint: skip-file
# fmt: off
import sys
import os
import asyncio
import json
import math
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.env import load_root_env

load_root_env()

import lib.embedding as embedding_shared

# Force set TEI_API from env
embedding_shared.TEI_API = os.getenv(
    'TEI_API',
    'http://192.168.1.204:8084',
)
print(f'DEBUG: TEI_API set to {embedding_shared.TEI_API}')

from lib.embedding import text_encode
from lib.db import execute_query, table_name


ARXIV_TABLE = table_name('data_arxiv')


async def main():
    print("Fetching top 10 arXiv papers...")
    sql = f"""
        SELECT
            id,
            abstract,
            COALESCE(introduction, '') AS introduction,
            dequantize_to_vector(vector)::text AS vector
        FROM {ARXIV_TABLE}
        ORDER BY id ASC
        LIMIT 10
    """
    rows = await execute_query(sql, ())

    print(f"Found {len(rows)} papers.")

    for i, row in enumerate(rows):
        paper_id = row['id']
        abstract = row['abstract'] or ""
        introduction = row['introduction'] or ""
        print(f"\n{'='*50}")
        print(f"[{i+1}/10] Checking Paper ID: {paper_id}")

        # Calculate new vector
        print("  Computing new vector...")
        combined_text = '\n\n'.join([
            part for part in [
                f'Abstract\n{abstract}' if abstract else '',
                f'Introduction\n{introduction}' if introduction else '',
            ] if part
        ])
        new_vector = await text_encode(combined_text)

        if not new_vector:
            print("  ERROR: Failed to compute vector (empty response).")
            continue

        stored_vector_val = row.get('vector')
        print(f"  Reading stored vector from {ARXIV_TABLE}.vector...")

        if stored_vector_val is None:
            print(f"  ERROR: No stored vector found in {ARXIV_TABLE}.vector.")
            continue
        print(f"  Stored Vector Type: {type(stored_vector_val)}")

        stored_vector = []
        if isinstance(stored_vector_val, str):
            # Attempt to parse "[x,y,z]" string
            try:
                stored_vector = json.loads(stored_vector_val)
            except json.JSONDecodeError:
                print(
                    "  Warning: JSON decode failed, checking if it is Postgres array format")
                if stored_vector_val.startswith('[') and stored_vector_val.endswith(']'):
                    try:
                        stored_vector = [
                            float(x) for x in stored_vector_val[1:-1].split(',')]
                    except:
                        print(
                            f"  Failed to parse vector string: {stored_vector_val[:50]}...")
        elif isinstance(stored_vector_val, list):
            stored_vector = stored_vector_val
        else:
            print(f"  Unknown stored vector format: {stored_vector_val}")

        print(f"  New Vector (first 5): {new_vector[:5]}")

        if stored_vector:
            print(f"  Stored Vector (first 5): {stored_vector[:5]}")

            if len(stored_vector) != len(new_vector):
                print(
                    f"  Mismatch! Length New: {len(new_vector)}, Stored: {len(stored_vector)}")
            else:
                # Compare
                # My new logic does L2 normalization.
                # If the stored vector was NOT normalized or normalized differently, they will differ.
                # Just report difference.
                diff_sum = sum(abs(n - s)
                               for n, s in zip(new_vector, stored_vector))
                print(f"  Total L1 Difference: {diff_sum:.6f}")

                # Check dot product (should be close to 1 if same direction and normalized)
                dot_prod = sum(
                    n * s for n, s in zip(new_vector, stored_vector))
                print(f"  Dot Product: {dot_prod:.6f}")

                if diff_sum < 0.01:
                    print("  Result: MATCH")
                else:
                    print("  Result: DIFFERENT")
        else:
            print("  Skipping comparison due to parse failure.")

if __name__ == "__main__":
    asyncio.run(main())
