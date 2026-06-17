import argparse
import asyncio
import json
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.env import load_root_env


load_root_env()

from lib.db import init_db
from lib.github_chunking import (
    GITHUB_CHUNK_POLICY_ID,
    GITHUB_DOCUMENT_CHUNK_MAX_BYTES,
    GITHUB_DOCUMENT_CHUNK_OVERLAP_BLOCKS,
    GITHUB_DOCUMENT_CHUNK_TARGET_BYTES,
    chunk_github_markdown,
    count_utf8_bytes,
)
from lib.github_repo import (
    get_github_document_row_by_identifier,
    get_github_markdown_from_cache_or_source,
    hash_github_document_content,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Preview GitHub markdown chunking without database writes.',
    )
    parser.add_argument(
        'target',
        help='GitHub identifier or local markdown file path.',
    )
    parser.add_argument(
        '--target-bytes',
        type=int,
        default=GITHUB_DOCUMENT_CHUNK_TARGET_BYTES,
        help='Preferred UTF-8 byte budget per chunk.',
    )
    parser.add_argument(
        '--max-bytes',
        type=int,
        default=GITHUB_DOCUMENT_CHUNK_MAX_BYTES,
        help='Hard UTF-8 byte limit per chunk before fallback splitting.',
    )
    parser.add_argument(
        '--overlap-blocks',
        type=int,
        default=GITHUB_DOCUMENT_CHUNK_OVERLAP_BLOCKS,
        help='Number of trailing blocks to carry into the next chunk.',
    )
    parser.add_argument(
        '--include-content',
        action='store_true',
        help='Include full chunk content in the JSON output.',
    )
    parser.add_argument(
        '--preview-chars',
        type=int,
        default=220,
        help='Preview characters to include for each chunk.',
    )
    return parser.parse_args()


async def _load_markdown(target: str) -> tuple[str, str]:
    path = Path(target).expanduser()
    if path.exists() and path.is_file():
        return path.read_text(encoding='utf-8'), str(path)

    await init_db(min_size=1, max_size=2, primary_only=True)
    row = await get_github_document_row_by_identifier(target)
    if row is None:
        raise RuntimeError(f'GitHub document not found: {target}')
    markdown = await get_github_markdown_from_cache_or_source(row)
    if not markdown:
        raise RuntimeError(f'GitHub markdown unavailable: {target}')
    return markdown, target


async def _run(args: argparse.Namespace) -> None:
    markdown, source = await _load_markdown(args.target)
    result = chunk_github_markdown(
        markdown,
        target_bytes=args.target_bytes,
        max_bytes=args.max_bytes,
        overlap_blocks=args.overlap_blocks,
    )
    chunks = []
    preview_chars = max(0, int(args.preview_chars))
    for index, content in enumerate(result.chunks):
        row = {
            'chunk_id': index,
            'utf8_bytes': count_utf8_bytes(content),
            'chars': len(content),
            'preview': content[:preview_chars],
        }
        if args.include_content:
            row['content'] = content
        chunks.append(row)

    print(json.dumps({
        'source': source,
        'content_hash': hash_github_document_content(markdown),
        'chunk_policy_id': GITHUB_CHUNK_POLICY_ID,
        'target_bytes': args.target_bytes,
        'max_bytes': args.max_bytes,
        'overlap_blocks': args.overlap_blocks,
        'chunk_count': len(result.chunks),
        'warnings': list(result.warnings),
        'chunks': chunks,
    }, ensure_ascii=False, indent=2))


def main() -> None:
    asyncio.run(_run(parse_args()))


if __name__ == '__main__':
    main()
