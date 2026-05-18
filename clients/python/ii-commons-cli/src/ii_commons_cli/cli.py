from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from ii_commons_cli.client import get_cutoff, get_markdown, get_meta, request_json


def _parse_csv(value: str | None) -> list[str] | None:
    if not value:
        return None
    items = [item.strip() for item in value.split(',') if item.strip()]
    return items or None


def _add_date_options(args: argparse.Namespace, options: dict[str, Any]) -> None:
    if args.start is not None:
        options['date_range_start'] = args.start
    if args.end is not None:
        options['date_range_end'] = args.end


def query_arxiv(args: argparse.Namespace) -> Any:
    options: dict[str, Any] = {
        'refine_query': not args.no_refine,
        'rerank': not args.no_rerank,
    }
    categories = _parse_csv(args.categories)
    organizations = _parse_csv(args.organizations)
    if categories:
        options['categories'] = categories
    if organizations:
        options['organizations'] = organizations
    _add_date_options(args, options)
    return request_json(
        'POST',
        '/api/query/arxiv',
        payload={
            'topic': args.topic,
            'max_results': args.max_results,
            'options': options,
        },
    )


def query_pubmed(args: argparse.Namespace) -> Any:
    options: dict[str, Any] = {
        'refine_query': not args.no_refine,
        'rerank': not args.no_rerank,
    }
    categories = _parse_csv(args.categories)
    journals = _parse_csv(args.journals)
    if categories:
        options['categories'] = categories
    if journals:
        options['journal'] = journals
    _add_date_options(args, options)
    return request_json(
        'POST',
        '/api/query/pubmed',
        payload={
            'topic': args.topic,
            'max_results': args.max_results,
            'options': options,
        },
    )


def query_policy(args: argparse.Namespace) -> Any:
    options: dict[str, Any] = {
        'refine_query': not args.no_refine,
        'rerank': not args.no_rerank,
    }
    jurisdictions = _parse_csv(args.jurisdictions)
    if jurisdictions:
        options['jurisdictions'] = jurisdictions
    if args.snippet_chars is not None:
        options['snippet_chars'] = args.snippet_chars
    return request_json(
        'POST',
        '/api/query/policy',
        payload={
            'topic': args.topic,
            'max_results': args.max_results,
            'options': options,
        },
    )


def do_meta(args: argparse.Namespace) -> Any:
    return get_meta(args.identifier)


def do_markdown(args: argparse.Namespace) -> Any:
    return get_markdown(args.identifier)


def do_cutoff(_args: argparse.Namespace) -> Any:
    return get_cutoff()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='ii-commons',
        description='CLI-first client for the II-Commons retrieval service.',
    )
    subparsers = parser.add_subparsers(dest='command', required=True)

    query = subparsers.add_parser('query', help='Search a supported corpus.')
    query_subparsers = query.add_subparsers(dest='corpus', required=True)

    arxiv = query_subparsers.add_parser('arxiv', help='Search arXiv.')
    arxiv.add_argument('topic')
    arxiv.add_argument('--max-results', type=int, default=10)
    arxiv.add_argument('--categories')
    arxiv.add_argument('--organizations')
    arxiv.add_argument('--start', type=int)
    arxiv.add_argument('--end', type=int)
    arxiv.add_argument('--no-refine', action='store_true')
    arxiv.add_argument('--no-rerank', action='store_true')
    arxiv.set_defaults(func=query_arxiv)

    pubmed = query_subparsers.add_parser('pubmed', help='Search PubMed.')
    pubmed.add_argument('topic')
    pubmed.add_argument('--max-results', type=int, default=10)
    pubmed.add_argument('--categories')
    pubmed.add_argument('--journals')
    pubmed.add_argument('--start', type=int)
    pubmed.add_argument('--end', type=int)
    pubmed.add_argument('--no-refine', action='store_true')
    pubmed.add_argument('--no-rerank', action='store_true')
    pubmed.set_defaults(func=query_pubmed)

    policy = query_subparsers.add_parser('policy', help='Search policy.')
    policy.add_argument('topic')
    policy.add_argument('--max-results', type=int, default=10)
    policy.add_argument('--jurisdictions')
    policy.add_argument('--snippet-chars', type=int)
    policy.add_argument('--no-refine', action='store_true')
    policy.add_argument('--no-rerank', action='store_true')
    policy.set_defaults(func=query_policy)

    meta = subparsers.add_parser('meta', help='Fetch metadata by identifier.')
    meta.add_argument('identifier')
    meta.set_defaults(func=do_meta)

    markdown = subparsers.add_parser('markdown', help='Fetch markdown by identifier.')
    markdown.add_argument('identifier')
    markdown.set_defaults(func=do_markdown)

    cutoff = subparsers.add_parser('cutoff', help='Fetch corpus freshness metadata.')
    cutoff.set_defaults(func=do_cutoff)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    data = args.func(args)
    json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write('\n')
    return 0

