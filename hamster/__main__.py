#!/usr/bin/env python3

import argparse
import logging
import sys
from pathlib import Path

if __package__ in {None, ''}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib.env import GlobalConfig, load_root_env


load_root_env()

if __package__ in {None, ''}:
    from hamster.main import run
else:
    from .main import run


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Run the hamster ingestion pipeline.',
    )
    parser.add_argument(
        'dataset',
        nargs='?',
        default=None,
        help='Optional dataset name, for example arxiv or medpub.',
    )
    parser.add_argument(
        '--page-size',
        type=int,
        default=0,
        help='Compatibility option for older runners.',
    )
    parser.add_argument(
        '-v',
        '--verbose',
        action='store_true',
        help='Enable debug logging.',
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=GlobalConfig.LOG_LEVEL,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    )
    if args.verbose:
        GlobalConfig.set_log_level(logging.DEBUG)
    run(args.dataset, page_size=args.page_size)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
