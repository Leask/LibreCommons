"""Minimal smoketest for the PubMed handler.

This script keeps dependencies light so we can validate the handler without
requiring optional services (local refine, embeddings, reranker). Use the CLI
flags below to probe specific combinations such as category/date filters.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Iterable, Optional

try:
    from handler._pubmed import (
        query_pubmed,
        QueryConfigurationPubMed,
        get_article_info_by_id,
        get_article_markdown_by_id,
        MAX_DISTANCE,
    )
except ModuleNotFoundError:
    print(
        "Could not import handler modules. Please run this script from the "
        "api_server root, e.g.\npython scripts/pubmed_smoketest.py"
    )
    sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a smoketest against the PubMed handler, bypassing cache by default.",
    )
    parser.add_argument(
        "--topic",
        default="type 2 diabetes",
        help="free-form topic or query string (default: %(default)s)",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=5,
        help="number of rows to request from the handler (default: %(default)s)",
    )
    parser.add_argument(
        "--category",
        action="append",
        dest="categories",
        help=(
            "repeat to require one or more categories (default: 'Insulin resistance'). "
            "Use --skip-assert-category to disable the category check."
        ),
    )
    parser.add_argument(
        "--journal",
        action="append",
        dest="journals",
        help=(
            "repeat to require journal filters (partial match, default: 'Diabetes'). "
            "Use --skip-assert-journal to disable the journal assertion."
        ),
    )
    parser.add_argument(
        "--date-start",
        type=int,
        default=2024,
        help="restrict to publications on/after this year (inclusive) (default: %(default)s)",
    )
    parser.add_argument(
        "--date-end",
        type=int,
        default=2024,
        help="restrict to publications on/before this year (inclusive) (default: %(default)s)",
    )
    parser.add_argument(
        "--keep-cache",
        action="store_true",
        help="honour existing cache entries instead of forcing a refresh",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help=(
            "increase output detail; use twice for handler debug logging "
            "(e.g. -v for detailed rows, -vv to pass debug=True to the handler)"
        ),
    )
    parser.add_argument(
        "--skip-assert-year",
        action="store_true",
        help="skip verifying that all results fall within the requested year range",
    )
    parser.add_argument(
        "--skip-assert-category",
        action="store_true",
        help="skip verifying that all results contain every required category",
    )
    parser.add_argument(
        "--skip-assert-journal",
        action="store_true",
        help="skip verifying that all results match the requested journal filter",
    )
    parser.add_argument(
        "--enable-embeddings",
        action="store_true",
        help="re-enable embedding searches (off by default for lightweight runs)",
    )
    parser.add_argument(
        "--require-vector-results",
        action="store_true",
        help="fail if no result includes embedding scores (implies --enable-embeddings)",
    )
    parser.add_argument(
        "--require-reranker",
        action="store_true",
        help="fail if reranker scores do not differ from fusion scores",
    )
    parser.add_argument(
        "--skip-assert-markdown",
        action="store_true",
        help="skip verifying that markdown export works for the first result",
    )
    return parser


def summarize_row(row: dict, index: int, verbose: int) -> str:
    base = f"{index:2d}. {row.get('title', '<untitled>')}"
    parts: list[str] = [base]
    url = row.get("url")
    if url:
        parts.append(f"   URL: {url}")
    pub_year = row.get("pub_date_year")
    categories = row.get("categories") or []
    journal = row.get("journal")
    if pub_year is not None:
        parts.append(f"   Year: {pub_year}")
    if journal:
        parts.append(f"   Journal: {journal}")
    if categories:
        parts.append(f"   Categories: {', '.join(categories)}")
    if verbose:
        parts.append(
            "   Scores: BM25(title/abstract/intro)="
            f"{row.get('title_bm25_score')}/{row.get('abstract_bm25_score')}/{row.get('introduction_bm25_score')} "
            f"fusion={row.get('fusion_score')}"
        )
    if verbose > 1:
        parts.append(f"   Full row: {row}")
    return "\n".join(parts)


def resolve_year(default_value: int, override: Optional[int]) -> int:
    return override if override is not None else default_value


async def smoketest(
    topic: str,
    max_results: int,
    categories: Optional[Iterable[str]],
    journals: Optional[Iterable[str]],
    date_start: Optional[int],
    date_end: Optional[int],
    refresh: bool,
    verbosity: int,
    assert_year: bool,
    assert_category: bool,
    assert_journal: bool,
    assert_markdown: bool,
    enable_embeddings: bool,
    require_vector_results: bool,
    require_reranker: bool,
) -> None:
    category_list = list(categories) if categories else None
    journal_list = [entry for entry in (journals or []) if entry]
    cfg = QueryConfigurationPubMed(
        refine_query=False,          # avoid the local refine service
        abstract_vector_weight=(
            QueryConfigurationPubMed.model_fields["abstract_vector_weight"].default
            if enable_embeddings else 0.0
        ),
        introduction_vector_weight=(
            QueryConfigurationPubMed.model_fields["introduction_vector_weight"].default
            if enable_embeddings else 0.0
        ),
        categories=category_list,
        journal=journal_list or None,
        date_range_start=resolve_year(
            QueryConfigurationPubMed.model_fields["date_range_start"].default,
            date_start,
        ),
        date_range_end=resolve_year(
            QueryConfigurationPubMed.model_fields["date_range_end"].default,
            date_end,
        ),
        refresh=refresh,
    )

    query_summary = (
        f"topic={topic!r}, max_results={max_results}, "
        f"categories={cfg.categories}, journal={cfg.journal}, "
        f"date_range=({cfg.date_range_start}, {cfg.date_range_end}), "
        f"refresh={cfg.refresh}, embeddings_enabled={enable_embeddings}, "
        f"require_reranker={require_reranker}"
    )

    if verbosity:
        print(
            "Running smoketest with configuration:\n"
            f"  {query_summary}\n"
        )

    print("=== Query Configuration ===")
    print(query_summary + "\n")

    results = await query_pubmed(
        topic,
        max_results=max_results,
        config=cfg,
        debug=verbosity > 1,
    )

    if not results:
        print("⚠️  No results returned by the handler.")
        return

    print("=== Search Results (Query Pipeline) ===")
    print(f"Query topic: {topic!r}")
    print(f"Returned {len(results)} articles:\n")
    for idx, row in enumerate(results, 1):
        print(summarize_row(row, idx, verbosity))
        print()

    failures = False

    expected_start = cfg.date_range_start
    expected_end = cfg.date_range_end

    print("=== Assertions ===")
    if assert_year:
        outside = [
            row for row in results
            if row.get("pub_date_year") is None
            or row["pub_date_year"] < expected_start
            or row["pub_date_year"] > expected_end
        ]
        if outside:
            failures = True
            print(
                f"❌ Year range assertion failed for {topic!r}: {len(outside)} result(s) outside "
                f"{expected_start}-{expected_end}."
            )
            for row in outside:
                print(
                    f"   - id={row.get('id')} year={row.get('pub_date_year')} "
                    f"title={row.get('title', '<untitled>')}"
                )
        else:
            print(
                f"✅ Year range assertion passed for {topic!r}: all {len(results)} result(s) within "
                f"{expected_start}-{expected_end}."
            )
            sample = results[0]
            print(
                f"   e.g. id={sample.get('id')} pub_date_year={sample.get('pub_date_year')}"
            )

    if assert_category:
        if category_list:
            missing = []
            required = set(category_list)
            for row in results:
                row_categories = set(row.get("categories") or [])
                missing_categories = required.difference(row_categories)
                if missing_categories:
                    missing.append((row, missing_categories))
            if missing:
                failures = True
                print(
                    f"❌ Category assertion failed for {topic!r}: {len(missing)} result(s) missing required categories."
                )
                for row, missing_categories in missing:
                    print(
                        f"   - id={row.get('id')} missing={sorted(missing_categories)} "
                        f"categories={row.get('categories')}"
                    )
            else:
                print(
                    f"✅ Category assertion passed for {topic!r}: all result(s) include {sorted(required)}."
                )
                sample = results[0]
                print(
                    f"   e.g. id={sample.get('id')} categories={sample.get('categories')}"
                )
        else:
            print("⚠️  Category assertion skipped: no --category values were supplied.")

    if assert_journal:
        if journal_list:
            missing = []
            normalized_targets = [target.lower() for target in journal_list]
            for row in results:
                journal_value = (row.get("journal") or "").lower()
                if not journal_value or not any(target in journal_value for target in normalized_targets):
                    missing.append((row.get("id"), row.get("journal")))
            if missing:
                failures = True
                print(
                    f"❌ Journal assertion failed for {topic!r}: "
                    f"{len(missing)} result(s) missing required journal substring."
                )
                for identifier, journal_value in missing:
                    print(f"   - id={identifier} journal={journal_value}")
            else:
                print(
                    f"✅ Journal assertion passed for {topic!r}: all result(s) include {normalized_targets}."
                )
                sample = results[0]
                print(
                    f"   e.g. id={sample.get('id')} journal={sample.get('journal')}"
                )
        else:
            print("⚠️  Journal assertion skipped: no --journal values were supplied.")

    if failures:
        raise SystemExit(1)

    # Sanity-check article metadata retrieval for the first result
    sample_id = str(results[0]["id"])
    try:
        article_detail = await get_article_info_by_id(sample_id, id_type="article_id")
    except Exception as exc:
        print(f"❌ Article detail lookup failed for id={sample_id}: {exc}")
        raise SystemExit(1) from exc

    if not article_detail:
        print(f"❌ Article detail lookup returned no data for id={sample_id}")
        raise SystemExit(1)

    raw_title = article_detail.get("title")
    detail_title = raw_title or "<missing title>"
    detail_journal = article_detail.get("journal") or "<missing journal>"
    detail_authors = article_detail.get("authors") or []
    if assert_journal and journal_list:
        normalized_targets = [target.lower() for target in journal_list]
        journal_lower = detail_journal.lower()
        if not any(target in journal_lower for target in normalized_targets):
            print(
                f"❌ Metadata journal mismatch for id={sample_id}: journal='{detail_journal}'"
            )
            raise SystemExit(1)
    print(
        f"✅ Metadata lookup assertion passed for {topic!r}: id={sample_id} "
        f"title='{detail_title[:80]}', journal='{detail_journal}', "
        f"authors={len(detail_authors)}"
    )

    if assert_markdown:
        try:
            markdown_blob = await get_article_markdown_by_id(sample_id)
        except Exception as exc:
            print(f"❌ Markdown lookup failed for id={sample_id}: {exc}")
            raise SystemExit(1) from exc

        if not markdown_blob or not markdown_blob.strip():
            print(f"❌ Markdown lookup returned empty output for id={sample_id}")
            raise SystemExit(1)

        title_snippet = (raw_title or "").strip()[:40]
        if title_snippet and title_snippet not in markdown_blob:
            print(
                f"❌ Markdown output missing expected title snippet for id={sample_id}"
            )
            raise SystemExit(1)

        print(
            f"✅ Markdown lookup assertion passed for {topic!r}: id={sample_id} "
            f"output={len(markdown_blob)} characters"
        )
    else:
        print("⚠️  Markdown assertion skipped by flag.")

    if require_vector_results:
        vector_hits = [
            row for row in results
            if (
                row.get("abstract_vector_distance") not in (None, MAX_DISTANCE)
                or row.get("introduction_vector_distance") not in (None, MAX_DISTANCE)
                or (row.get("abstract_vector_similarity") or 0) > 0
                or (row.get("introduction_vector_similarity") or 0) > 0
            )
        ]
        if not vector_hits:
            print(
                "❌ Vector assertion failed: no results populated embedding metrics. "
                "Confirm the embedding backend is available and --enable-embeddings is set."
            )
            raise SystemExit(1)
        print(
            f"✅ Vector assertion passed: {len(vector_hits)} result(s) include embedding scores."
        )

    if require_reranker:
        rerank_span = [
            row for row in results
            if row.get("rank_score") is not None
            and row.get("fusion_score") is not None
            and abs((row["rank_score"] or 0) - (row["fusion_score"] or 0)) > 1e-6
        ]
        if not rerank_span:
            print(
                "❌ Reranker assertion failed: no results show rank scores differing from fusion scores. "
                "Ensure the reranker service is reachable or omit --require-reranker."
            )
            raise SystemExit(1)
        print(
            f"✅ Reranker assertion passed: {len(rerank_span)} result(s) updated by reranker."
        )


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # Default test configuration when no categories were supplied
    categories = args.categories if args.categories else ["Insulin resistance"]
    journals = args.journals if args.journals else ["Diabetes"]
    assert_year = not args.skip_assert_year
    assert_category = not args.skip_assert_category
    assert_journal = not args.skip_assert_journal
    assert_markdown = not args.skip_assert_markdown
    enable_embeddings = args.enable_embeddings or args.require_vector_results
    require_vector_results = args.require_vector_results
    require_reranker = args.require_reranker
    try:
        asyncio.run(
            smoketest(
                topic=args.topic,
                max_results=args.max_results,
                categories=categories,
                journals=journals,
                date_start=args.date_start,
                date_end=args.date_end,
                refresh=not args.keep_cache,
                verbosity=args.verbose,
                assert_year=assert_year,
                assert_category=assert_category,
                assert_journal=assert_journal,
                assert_markdown=assert_markdown,
                enable_embeddings=enable_embeddings,
                require_vector_results=require_vector_results,
                require_reranker=require_reranker,
            )
        )
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
