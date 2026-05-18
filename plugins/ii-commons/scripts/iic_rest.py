#!/usr/bin/env python3
"""Small REST fallback client for II-Commons skills."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


DEFAULT_API_ROOT = 'https://commons.kalos.art'


def _api_root() -> str:
    return os.getenv('II_COMMONS_API_ROOT', DEFAULT_API_ROOT).rstrip('/')


def _request_json(
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
) -> Any:
    data = None
    headers = {
        'Accept': 'application/json',
        'User-Agent': 'II-Commons-Codex-Plugin/0.1',
    }
    if payload is not None:
        data = json.dumps(payload).encode('utf-8')
        headers['Content-Type'] = 'application/json'

    api_key = os.getenv('II_COMMONS_API_KEY')
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'

    request = Request(
        f'{_api_root()}{path}',
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urlopen(request, timeout=120) as response:
            return json.loads(response.read().decode('utf-8'))
    except HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')
        raise SystemExit(f'HTTP {exc.code}: {detail}') from exc
    except URLError as exc:
        raise SystemExit(f'Request failed: {exc.reason}') from exc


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
    return _request_json(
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
    return _request_json(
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
    return _request_json(
        'POST',
        '/api/query/policy',
        payload={
            'topic': args.topic,
            'max_results': args.max_results,
            'options': options,
        },
    )


def get_meta(args: argparse.Namespace) -> Any:
    identifier = quote(args.identifier, safe='')
    return _request_json('GET', f'/api/meta/{identifier}')


def get_markdown(args: argparse.Namespace) -> Any:
    identifier = quote(args.identifier, safe='')
    return _request_json('GET', f'/api/markdown/json/{identifier}')


def get_cutoff(_args: argparse.Namespace) -> Any:
    return _request_json('GET', '/api/knowledge/cutoff')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Call II-Commons REST APIs for search and markdown retrieval.',
    )
    subparsers = parser.add_subparsers(dest='command', required=True)

    arxiv = subparsers.add_parser('query-arxiv')
    arxiv.add_argument('topic')
    arxiv.add_argument('--max-results', type=int, default=10)
    arxiv.add_argument('--categories')
    arxiv.add_argument('--organizations')
    arxiv.add_argument('--start', type=int)
    arxiv.add_argument('--end', type=int)
    arxiv.add_argument('--no-refine', action='store_true')
    arxiv.add_argument('--no-rerank', action='store_true')
    arxiv.set_defaults(func=query_arxiv)

    pubmed = subparsers.add_parser('query-pubmed')
    pubmed.add_argument('topic')
    pubmed.add_argument('--max-results', type=int, default=10)
    pubmed.add_argument('--categories')
    pubmed.add_argument('--journals')
    pubmed.add_argument('--start', type=int)
    pubmed.add_argument('--end', type=int)
    pubmed.add_argument('--no-refine', action='store_true')
    pubmed.add_argument('--no-rerank', action='store_true')
    pubmed.set_defaults(func=query_pubmed)

    policy = subparsers.add_parser('query-policy')
    policy.add_argument('topic')
    policy.add_argument('--max-results', type=int, default=10)
    policy.add_argument('--jurisdictions')
    policy.add_argument('--snippet-chars', type=int)
    policy.add_argument('--no-refine', action='store_true')
    policy.add_argument('--no-rerank', action='store_true')
    policy.set_defaults(func=query_policy)

    meta = subparsers.add_parser('meta')
    meta.add_argument('identifier')
    meta.set_defaults(func=get_meta)

    markdown = subparsers.add_parser('markdown')
    markdown.add_argument('identifier')
    markdown.set_defaults(func=get_markdown)

    cutoff = subparsers.add_parser('cutoff')
    cutoff.set_defaults(func=get_cutoff)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    data = args.func(args)
    json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write('\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
