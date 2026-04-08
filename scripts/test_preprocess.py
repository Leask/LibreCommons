import asyncio
import sys
import os
import argparse

# Ensure imports from root are possible
root = os.getcwd()
sys.path.append(root)

from hamster.postprocess import get_document_ready

async def main():
    parser = argparse.ArgumentParser(description="Test preprocess get_document_ready")
    parser.add_argument("document_id", type=str, help="The document ID to process (e.g. arxiv:id:1234 or pubmed:3657780)")
    parser.add_argument("--execute", action="store_true", help="Execute for real (disable dry-run)")

    args = parser.parse_args()

    document_id = args.document_id
    dry_run = not args.execute

    from lib.db import query
    try:
        rows = await query('SELECT current_database() AS db_name')
        db_name = rows[0]['db_name']
        print(f"Connected to database: {db_name}")
    except Exception as e:
        print(f"Failed to get DB name: {e}")

    print(f"Processing {document_id} with dry_run={dry_run}...")

    try:
        result = await get_document_ready(document_id, dry_run=dry_run)
        print(f"Result: {result}")
    except Exception as e:
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    asyncio.run(main())
