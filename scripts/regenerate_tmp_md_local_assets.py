#!/usr/bin/env python3

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.arxiv import html_and_pack_arxiv_markdown


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Regenerate tmp_md samples with local mirrored assets.',
    )
    parser.add_argument(
        '--summary',
        default='tmp_md/summary.json',
        help='Path to tmp_md summary JSON.',
    )
    parser.add_argument(
        '--concurrency',
        type=int,
        default=4,
        help='Maximum concurrent HTML fetches.',
    )
    parser.add_argument(
        '--limit',
        type=int,
        default=0,
        help='Optional max number of files to regenerate.',
    )
    return parser.parse_args()


async def regenerate_one(
    row: dict,
    index: int,
    total: int,
    semaphore: asyncio.Semaphore,
) -> tuple[str, str]:
    paper_id = str(row['paper_id'])
    markdown_path = Path(row['path'])
    asset_dir = markdown_path.parent / 'assets' / markdown_path.stem
    asset_prefix = f'assets/{markdown_path.stem}'

    async with semaphore:
        print(f'[{index}/{total}] fetching {paper_id} -> {markdown_path}')
        if asset_dir.exists():
            shutil.rmtree(asset_dir)

        markdown, _ = await html_and_pack_arxiv_markdown(
            paper_id,
            cache=False,
            document_id=f'arxiv:id:{paper_id}',
            local_image_dir=asset_dir,
            local_image_prefix=asset_prefix,
        )

        markdown_path.write_text(markdown, encoding='utf-8')
        print(
            f'[{index}/{total}] wrote {markdown_path} '
            f'assets={len(list(asset_dir.iterdir())) if asset_dir.exists() else 0}'
        )
        return paper_id, str(markdown_path)


async def main() -> int:
    args = parse_args()
    summary_path = Path(args.summary)
    summary = json.loads(summary_path.read_text(encoding='utf-8'))
    rows = [row for row in summary.get('results', []) if row.get('ok')]
    if args.limit > 0:
        rows = rows[:args.limit]

    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    total = len(rows)
    failures = []

    tasks = [
        regenerate_one(row, index, total, semaphore)
        for index, row in enumerate(rows, start=1)
    ]

    for result in await asyncio.gather(*tasks, return_exceptions=True):
        if isinstance(result, Exception):
            failures.append(result)

    if failures:
        for failure in failures:
            print(f'ERROR: {failure}')
        return 1

    print(f'Completed regeneration for {total} files.')
    return 0


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
