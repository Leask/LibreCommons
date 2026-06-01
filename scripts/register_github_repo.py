import argparse
import asyncio
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.db import init_db
from lib.env import load_root_env
from lib.github_repo import register_github_repo_source


load_root_env()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Register a GitHub repo for Commons ingestion.',
    )
    parser.add_argument(
        'repo',
        help='Repo spec in the form <owner>/<repo>.',
    )
    parser.add_argument(
        '--branch',
        default='main',
        help='Branch to track. Defaults to main.',
    )
    parser.add_argument(
        '--include',
        action='append',
        default=None,
        help='Include glob for candidate files. Can be provided multiple times.',
    )
    parser.add_argument(
        '--exclude',
        action='append',
        default=None,
        help='Exclude glob for candidate files. Can be provided multiple times.',
    )
    parser.add_argument(
        '--disable',
        action='store_true',
        help='Register the repo in disabled state.',
    )
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> None:
    await init_db(min_size=1, max_size=2, primary_only=True)
    row = await register_github_repo_source(
        args.repo,
        branch=args.branch,
        include_globs=args.include,
        exclude_globs=args.exclude,
        enabled=not args.disable,
    )
    print(row)


def main() -> None:
    asyncio.run(_run(parse_args()))


if __name__ == '__main__':
    main()
