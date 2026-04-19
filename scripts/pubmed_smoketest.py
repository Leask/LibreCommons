"""Minimal smoketest for the PubMed handler.

This script keeps dependencies light so we can validate the handler without
requiring optional services (local refine, embeddings, reranker). Use the CLI
flags below to probe specific combinations such as category/date filters.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import date
from pathlib import Path
from typing import Iterable, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_DAY_RANGE_TOPIC = "diabetes"
DEFAULT_DAY_RANGE_START = 20220101
DEFAULT_DAY_RANGE_END = 20220110
DEFAULT_DAY_RANGE_MAX_RESULTS = 5
DEFAULT_MONTH_RANGE_TOPIC = "type 2 diabetes"
DEFAULT_MONTH_RANGE_START = 202201
DEFAULT_MONTH_RANGE_END = 202201
DEFAULT_MONTH_RANGE_MAX_RESULTS = 5

try:
    from lib.pubmed import (
        query_pubmed,
        QueryConfigurationPubMed,
        get_article_info_by_id,
        get_article_markdown_by_id,
        MAX_DISTANCE,
        range_value_to_date,
    )
except ModuleNotFoundError:
    print(
        "Could not import handler modules. Please run this script from the "
        "repository root, e.g.\npython scripts/pubmed_smoketest.py"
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
        help=(
            "restrict to publications on/after this date (YYYY, YYYYMM, or YYYYMMDD; "
            "use 0 to leave open, default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--date-end",
        type=int,
        default=2024,
        help=(
            "restrict to publications on/before this date (YYYY, YYYYMM, or YYYYMMDD; "
            "use 0 to leave open, default: %(default)s)"
        ),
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
        help="skip verifying that all results fall within the requested date range",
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
    parser.add_argument(
        "--skip-day-range-smoke",
        action="store_true",
        help="skip running the built-in day-level date range regression test",
    )
    parser.add_argument(
        "--skip-month-range-smoke",
        action="store_true",
        help="skip running the built-in month-level date range regression test",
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


def resolve_range_value(default_value: int, override: Optional[int]) -> int:
    return override if override is not None else default_value


def determine_precision(raw_value: Optional[int]) -> Optional[str]:
    if not raw_value:
        return None
    digits = "".join(ch for ch in str(raw_value) if ch.isdigit())
    if len(digits) >= 8:
        day_fragment = digits[6:8]
        if day_fragment and day_fragment != "00":
            return "day"
    if len(digits) >= 6:
        month_fragment = digits[4:6]
        if month_fragment and month_fragment != "00":
            return "month"
    if len(digits) >= 4:
        return "year"
    return None


def get_bound_info(
    raw_value: Optional[int],
    normalized_value: Optional[int],
) -> tuple[Optional[int], Optional[date], Optional[str]]:
    if not raw_value and not normalized_value:
        return None, None, None
    precision = determine_precision(raw_value)
    normalized = normalized_value if normalized_value else None
    bound_date: Optional[date] = None
    if normalized:
        try:
            bound_date = range_value_to_date(normalized)
        except Exception:
            bound_date = None
    return normalized, bound_date, precision


def coerce_result_date(row: dict, key: str) -> Optional[date]:
    value = row.get(key)
    if value is None:
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def ensure_date(value: Optional[date], fallback: Optional[date]) -> Optional[date]:
    return value if value is not None else fallback


def format_date(value: Optional[date]) -> str:
    if value is None:
        return "<unknown>"
    return value.isoformat()


async def smoketest(
    topic: str,
    max_results: int,
    categories: Optional[Iterable[str]],
    journals: Optional[Iterable[str]],
    date_start: Optional[int],
    date_end: Optional[int],
    raw_date_start: Optional[int],
    raw_date_end: Optional[int],
    refresh: bool,
    verbosity: int,
    assert_year: bool,
    assert_category: bool,
    assert_journal: bool,
    assert_markdown: bool,
    enable_embeddings: bool,
    require_vector_results: bool,
    require_reranker: bool,
    label: str,
) -> dict:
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
        date_range_start=resolve_range_value(
            QueryConfigurationPubMed.model_fields["date_range_start"].default,
            date_start,
        ),
        date_range_end=resolve_range_value(
            QueryConfigurationPubMed.model_fields["date_range_end"].default,
            date_end,
        ),
        refresh=refresh,
    )

    raw_start_value = raw_date_start if raw_date_start is not None else date_start
    raw_end_value = raw_date_end if raw_date_end is not None else date_end

    query_summary = (
        f"label={label!r}, topic={topic!r}, max_results={max_results}, "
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
        return {"label": label, "status": "skipped", "reason": "no results"}

    print("=== Search Results (Query Pipeline) ===")
    print(f"Query topic: {topic!r}")
    print(f"Returned {len(results)} articles:\n")
    for idx, row in enumerate(results, 1):
        print(summarize_row(row, idx, verbosity))
        print()

    failures = False
    normalized_start, start_date_obj, start_precision = get_bound_info(
        raw_start_value, cfg.date_range_start
    )
    normalized_end, end_date_obj, end_precision = get_bound_info(
        raw_end_value, cfg.date_range_end
    )

    print("=== Assertions ===")
    if assert_year:
        if not normalized_start and not normalized_end:
            print("⚠️  Date-range assertion skipped: no date filters were supplied.")
        else:
            range_failures = []
            missing_bounds = []
            missing_day_precision = []
            day_precision_required = any(precision == "day" for precision in (start_precision, end_precision))
            for row in results:
                first_day = coerce_result_date(row, "pub_date_first_day")
                last_day = coerce_result_date(row, "pub_date_last_day")
                row_year = row.get("pub_date_year")
                if row_year and (first_day is None or last_day is None):
                    try:
                        fallback_first = date(row_year, 1, 1)
                        fallback_last = date(row_year, 12, 31)
                    except ValueError:
                        fallback_first = fallback_last = None
                    first_day = ensure_date(first_day, fallback_first)
                    last_day = ensure_date(last_day, fallback_last)
                if first_day is None or last_day is None:
                    missing_bounds.append(row)
                    continue

                if start_date_obj and last_day < start_date_obj:
                    range_failures.append((row, first_day, last_day))
                    continue
                if end_date_obj and first_day > end_date_obj:
                    range_failures.append((row, first_day, last_day))
                    continue

                if start_precision == "day" and start_date_obj and first_day < start_date_obj:
                    range_failures.append((row, first_day, last_day))
                    continue
                if end_precision == "day" and end_date_obj and last_day > end_date_obj:
                    range_failures.append((row, first_day, last_day))
                    continue

                raw_day_value = row.get("pub_date_day")
                try:
                    normalized_day_value = int(raw_day_value)
                except (TypeError, ValueError):
                    normalized_day_value = 0
                if day_precision_required and normalized_day_value == 0:
                    missing_day_precision.append(row)

            if range_failures or missing_bounds or missing_day_precision:
                failures = True
                if range_failures:
                    print(
                        f"❌ Date range assertion failed: {len(range_failures)} result(s) fall outside the requested interval."
                    )
                    for row, first_day, last_day in range_failures[:5]:
                        print(
                            f"   - id={row.get('id')} span=({format_date(first_day)}..{format_date(last_day)}) "
                            f"title={row.get('title', '<untitled>')[:60]}"
                        )
                if missing_bounds:
                    print(
                        f"❌ Date range assertion failed: {len(missing_bounds)} result(s) missing normalized date bounds."
                    )
                    for row in missing_bounds[:5]:
                        print(
                            f"   - id={row.get('id')} pub_date_year={row.get('pub_date_year')} "
                            f"raw_first={row.get('pub_date_first_day')} raw_last={row.get('pub_date_last_day')}"
                        )
                if missing_day_precision:
                    print(
                        f"❌ Date range assertion failed: {len(missing_day_precision)} result(s) lack day precision "
                        "despite day-level filters."
                    )
                    for row in missing_day_precision[:5]:
                        print(
                            f"   - id={row.get('id')} date_day={row.get('pub_date_day')} "
                            f"span=({row.get('pub_date_first_day')}, {row.get('pub_date_last_day')})"
                        )
            else:
                print(
                    "✅ Date range assertion passed: all results respect the requested interval "
                    f"({format_date(start_date_obj)} .. {format_date(end_date_obj)})"
                )
                sample = results[0]
                first_day = coerce_result_date(sample, "pub_date_first_day")
                print(
                    f"   e.g. id={sample.get('id')} span=({format_date(first_day)}.."
                    f"{format_date(coerce_result_date(sample, 'pub_date_last_day'))})"
                )
        # Legacy compatibility: also surface the set of years returned.
        years = {row.get("pub_date_year") for row in results if row.get("pub_date_year") is not None}
        if years:
            print(f"   Result years observed: {sorted(years)}")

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
        article_detail = await get_article_info_by_id(
            sample_id,
            id_type="pmcid",
        )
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

    return {
        "label": label,
        "status": "passed",
        "result_count": len(results),
        "topic": topic,
        "date_range": (cfg.date_range_start, cfg.date_range_end),
    }

async def run_day_range_regression(
    refresh: bool,
    verbosity: int,
    assert_year: bool,
    assert_markdown: bool,
    enable_embeddings: bool,
) -> dict:
    print(
        "\n\n=== Running default day-range regression ==="
        f"\n  topic={DEFAULT_DAY_RANGE_TOPIC!r}, date_range=({DEFAULT_DAY_RANGE_START}, {DEFAULT_DAY_RANGE_END})\n"
    )
    return await smoketest(
        topic=DEFAULT_DAY_RANGE_TOPIC,
        max_results=DEFAULT_DAY_RANGE_MAX_RESULTS,
        categories=None,
        journals=None,
        date_start=DEFAULT_DAY_RANGE_START,
        date_end=DEFAULT_DAY_RANGE_END,
        raw_date_start=DEFAULT_DAY_RANGE_START,
        raw_date_end=DEFAULT_DAY_RANGE_END,
        refresh=refresh,
        verbosity=verbosity,
        assert_year=assert_year,
        assert_category=False,
        assert_journal=False,
        assert_markdown=assert_markdown,
        enable_embeddings=enable_embeddings,
        require_vector_results=False,
        require_reranker=False,
        label="day-range regression",
    )


async def run_month_range_regression(
    refresh: bool,
    verbosity: int,
    assert_year: bool,
    assert_markdown: bool,
    enable_embeddings: bool,
) -> dict:
    print(
        "\n\n=== Running default month-range regression ==="
        f"\n  topic={DEFAULT_MONTH_RANGE_TOPIC!r}, month_range=({DEFAULT_MONTH_RANGE_START}, {DEFAULT_MONTH_RANGE_END})\n"
    )
    return await smoketest(
        topic=DEFAULT_MONTH_RANGE_TOPIC,
        max_results=DEFAULT_MONTH_RANGE_MAX_RESULTS,
        categories=None,
        journals=None,
        date_start=DEFAULT_MONTH_RANGE_START,
        date_end=DEFAULT_MONTH_RANGE_END,
        raw_date_start=DEFAULT_MONTH_RANGE_START,
        raw_date_end=DEFAULT_MONTH_RANGE_END,
        refresh=refresh,
        verbosity=verbosity,
        assert_year=assert_year,
        assert_category=False,
        assert_journal=False,
        assert_markdown=assert_markdown,
        enable_embeddings=enable_embeddings,
        require_vector_results=False,
        require_reranker=False,
        label="month-range regression",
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

    async def runner() -> list[dict]:
        summaries: list[dict] = []
        summaries.append(
            await smoketest(
                topic=args.topic,
                max_results=args.max_results,
                categories=categories,
                journals=journals,
                date_start=args.date_start,
                date_end=args.date_end,
                raw_date_start=args.date_start,
                raw_date_end=args.date_end,
                refresh=not args.keep_cache,
                verbosity=args.verbose,
                assert_year=assert_year,
                assert_category=assert_category,
                assert_journal=assert_journal,
                assert_markdown=assert_markdown,
                enable_embeddings=enable_embeddings,
                require_vector_results=require_vector_results,
                require_reranker=require_reranker,
                label="primary query",
            )
        )

        if assert_year and not args.skip_day_range_smoke:
            summaries.append(
                await run_day_range_regression(
                    refresh=not args.keep_cache,
                    verbosity=args.verbose,
                    assert_year=assert_year,
                    assert_markdown=assert_markdown,
                    enable_embeddings=enable_embeddings,
                )
            )
        if assert_year and not args.skip_month_range_smoke:
            summaries.append(
                await run_month_range_regression(
                    refresh=not args.keep_cache,
                    verbosity=args.verbose,
                    assert_year=assert_year,
                    assert_markdown=assert_markdown,
                    enable_embeddings=enable_embeddings,
                )
            )

        return summaries

    try:
        summaries = asyncio.run(runner())
    except KeyboardInterrupt:
        return 130
    if summaries:
        print("\n=== Smoketest Summary ===")
        for entry in summaries:
            status = entry.get("status", "unknown").upper()
            label = entry.get("label", "<unnamed>")
            note = ""
            if status == "PASSED":
                note = f"(results={entry.get('result_count')})"
            elif status == "SKIPPED":
                reason = entry.get("reason", "")
                note = f"(reason={reason})" if reason else ""
            print(f"[{status}] {label} {note}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
