import asyncio
import os
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable, Iterable, Sequence
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from handler.db import execute_query

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
MAX_URLS_PER_SITEMAP = 1000


async def _run_query(sql: str, values: list) -> list[dict]:
    return await asyncio.to_thread(execute_query, sql, values)


def _format_lastmod(value: datetime | date | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    return value.isoformat()


def _is_newer(candidate: datetime | date | None, current: datetime | date | None) -> bool:
    if candidate is None:
        return False
    if current is None:
        return True
    return candidate > current


def _build_where_clause(dataset: "SitemapDataset", *clauses: str) -> str:
    filters: list[str] = list(dataset.base_filters)
    filters.extend(clause for clause in clauses if clause)
    return " AND ".join(filters) if filters else "1=1"


async def _get_max_digits(dataset: "SitemapDataset") -> int:
    where_clause = _build_where_clause(dataset)
    sql = (
        f"SELECT MAX({dataset.id_column}) AS max_identifier "
        f"FROM {dataset.table}"
    )
    if where_clause != "1=1":
        sql += f" WHERE {where_clause}"
    rows = await _run_query(sql, [])
    if not rows:
        return 0
    max_identifier = rows[0].get("max_identifier")
    if max_identifier is None:
        return 0
    return len(str(int(max_identifier)))


def _compute_prefix_ranges(prefix: str, max_digits: int) -> list[tuple[int, int]]:
    if not prefix:
        return []
    prefix_len = len(prefix)
    if prefix_len > max_digits:
        return []
    prefix_int = int(prefix)
    ranges: list[tuple[int, int]] = []
    factor = 1
    for _ in range(max_digits - prefix_len + 1):
        lower = prefix_int * factor
        upper = (prefix_int + 1) * factor - 1
        ranges.append((lower, upper))
        factor *= 10
    return ranges


def _build_range_clause(dataset: "SitemapDataset", ranges: Sequence[tuple[int, int]]) -> tuple[str, list[int]]:
    if not ranges:
        return "0=1", []
    parts: list[str] = []
    params: list[int] = []
    for lower, upper in ranges:
        parts.append(f"({dataset.id_column} BETWEEN %s AND %s)")
        params.extend([lower, upper])
    return "(" + " OR ".join(parts) + ")", params


@dataclass(frozen=True)
class SitemapValue:
    value: str
    lastmod: datetime | date | None


@dataclass(frozen=True)
class SitemapChild:
    char: str
    lastmod: datetime | date | None


@dataclass(frozen=True)
class SitemapLocation:
    loc: str
    lastmod: datetime | date | None = None


@dataclass(frozen=True)
class SitemapUrlEntry:
    loc: str
    lastmod: datetime | date | None = None


@dataclass(frozen=True)
class SitemapDataset:
    key: str
    table: str
    id_column: str  # e.g. "ts_arxiv.id"
    value_select: str  # e.g. "ts_arxiv.hash AS value"
    allowed_chars: frozenset[str]
    url_builder: Callable[[Request, str], list[str]]
    value_alias: str = "value"
    order_expression: str | None = None
    base_filters: tuple[str, ...] = ()
    lastmod_expression: str | None = None
    lastmod_alias: str = "lastmod"

    def normalize_prefix(self, raw_prefix: str | None) -> str:
        if raw_prefix is None:
            return ""
        prefix = raw_prefix.strip().lower()
        for char in prefix:
            if char not in self.allowed_chars:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid prefix character '{char}' for sitemap '{self.key}'.",
                )
        return prefix


def _has_invalid_leading_zero(prefix: str) -> bool:
    return len(prefix) > 1 and prefix.startswith("0")


async def dataset_exact_lastmod(dataset: SitemapDataset, prefix: str) -> tuple[bool, datetime | date | None]:
    if not prefix or _has_invalid_leading_zero(prefix):
        return False, None
    prefix_int = int(prefix)
    where_clause = _build_where_clause(dataset, f"{dataset.id_column} = %s")
    values: list[int] = [prefix_int]
    if dataset.lastmod_expression:
        sql = (
            f"SELECT {dataset.lastmod_expression} AS {dataset.lastmod_alias} "
            f"FROM {dataset.table} "
            f"WHERE {where_clause} "
            "LIMIT 1"
        )
    else:
        sql = (
            "SELECT 1 AS exists_flag "
            f"FROM {dataset.table} "
            f"WHERE {where_clause} "
            "LIMIT 1"
        )
    rows = await _run_query(sql, values)
    if not rows:
        return False, None
    lastmod = rows[0].get(dataset.lastmod_alias) if dataset.lastmod_expression else None
    return True, lastmod


async def dataset_child_characters(dataset: SitemapDataset, prefix: str) -> list[SitemapChild]:
    max_digits = await _get_max_digits(dataset)
    if max_digits == 0:
        return []
    result: list[SitemapChild] = []
    for char in sorted(dataset.allowed_chars):
        child_prefix = prefix + char
        if _has_invalid_leading_zero(child_prefix):
            continue
        ranges = _compute_prefix_ranges(child_prefix, max_digits)
        if not ranges:
            continue
        range_clause, params = _build_range_clause(dataset, ranges)
        where_clause = _build_where_clause(dataset, range_clause)
        if dataset.lastmod_expression:
            sql = (
                "SELECT COUNT(*) AS row_count, "
                f"MAX({dataset.lastmod_expression}) AS {dataset.lastmod_alias} "
                f"FROM {dataset.table} "
                f"WHERE {where_clause}"
            )
        else:
            sql = (
                "SELECT COUNT(*) AS row_count "
                f"FROM {dataset.table} "
                f"WHERE {where_clause}"
            )
        rows = await _run_query(sql, params)
        if not rows:
            continue
        count = rows[0].get("row_count") or 0
        if count:
            lastmod = rows[0].get(dataset.lastmod_alias) if dataset.lastmod_expression else None
            result.append(SitemapChild(char=char, lastmod=lastmod))
    return result


async def dataset_values(dataset: SitemapDataset, prefix: str) -> list[SitemapValue]:
    if not prefix:
        raise HTTPException(status_code=400, detail="Prefix is required for URL sitemap.")

    order_expr = dataset.order_expression or dataset.value_alias
    if _has_invalid_leading_zero(prefix):
        return []
    prefix_int = int(prefix)
    lastmod_select = ""
    if dataset.lastmod_expression:
        lastmod_select = f", {dataset.lastmod_expression} AS {dataset.lastmod_alias}"
    where_clause = _build_where_clause(dataset, f"{dataset.id_column} = %s")
    sql = (
        f"SELECT {dataset.value_select} "
        f"{lastmod_select} "
        f"FROM {dataset.table} "
        f"WHERE {where_clause} "
        f"ORDER BY {order_expr} "
        f"LIMIT {MAX_URLS_PER_SITEMAP + 1}"
    )
    rows = await _run_query(sql, [prefix_int])
    if len(rows) > MAX_URLS_PER_SITEMAP:
        raise HTTPException(
            status_code=409,
            detail=(
                "Too many URLs for prefix; request a deeper prefix to stay within sitemap limits."
            ),
        )
    values: list[SitemapValue] = []
    for row in rows:
        raw_value = row.get(dataset.value_alias)
        if not raw_value:
            continue
        lastmod = row.get(dataset.lastmod_alias) if dataset.lastmod_expression else None
        values.append(SitemapValue(value=str(raw_value), lastmod=lastmod))
    return values


async def dataset_prefix_values(dataset: SitemapDataset, prefix: str) -> tuple[list[SitemapValue], bool]:
    if _has_invalid_leading_zero(prefix):
        return [], False
    max_digits = await _get_max_digits(dataset)
    ranges = _compute_prefix_ranges(prefix, max_digits)
    if not ranges:
        return [], False
    range_clause, params = _build_range_clause(dataset, ranges)
    order_expr = dataset.order_expression or dataset.value_alias
    lastmod_select = ""
    if dataset.lastmod_expression:
        lastmod_select = f", {dataset.lastmod_expression} AS {dataset.lastmod_alias}"
    where_clause = _build_where_clause(dataset, range_clause)
    sql = (
        f"SELECT {dataset.value_select} "
        f"{lastmod_select} "
        f"FROM {dataset.table} "
        f"WHERE {where_clause} "
        f"ORDER BY {order_expr} "
        f"LIMIT {MAX_URLS_PER_SITEMAP + 1}"
    )
    rows = await _run_query(sql, params)
    truncated = len(rows) > MAX_URLS_PER_SITEMAP
    if truncated:
        rows = rows[:MAX_URLS_PER_SITEMAP]
    values: list[SitemapValue] = []
    for row in rows:
        raw_value = row.get(dataset.value_alias)
        if not raw_value:
            continue
        lastmod = row.get(dataset.lastmod_alias) if dataset.lastmod_expression else None
        values.append(SitemapValue(value=str(raw_value), lastmod=lastmod))
    return values, truncated


def _deduplicate_urls(urls: Sequence[SitemapUrlEntry]) -> list[SitemapUrlEntry]:
    dedup: dict[str, SitemapUrlEntry] = {}
    for entry in urls:
        existing = dedup.get(entry.loc)
        if _is_newer(entry.lastmod, existing.lastmod if existing else None):
            dedup[entry.loc] = entry
        elif entry.loc not in dedup:
            dedup[entry.loc] = entry
    return list(dedup.values())


def build_sitemap_index(locations: Iterable[SitemapLocation | str]) -> bytes:
    import xml.etree.ElementTree as ET

    root = ET.Element("sitemapindex", xmlns=SITEMAP_NS)
    for loc in locations:
        if isinstance(loc, SitemapLocation):
            location = loc.loc
            lastmod_value = loc.lastmod
        else:
            location = loc
            lastmod_value = None
        sitemap_el = ET.SubElement(root, "sitemap")
        loc_el = ET.SubElement(sitemap_el, "loc")
        loc_el.text = location
        if lastmod_value:
            lastmod_el = ET.SubElement(sitemap_el, "lastmod")
            formatted = _format_lastmod(lastmod_value)
            if formatted:
                lastmod_el.text = formatted
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def build_urlset(urls: Iterable[SitemapUrlEntry | str]) -> bytes:
    import xml.etree.ElementTree as ET

    if not isinstance(urls, Sequence):
        urls = list(urls)

    entries: list[SitemapUrlEntry] = []
    for loc in urls:
        if isinstance(loc, SitemapUrlEntry):
            entries.append(loc)
        else:
            entries.append(SitemapUrlEntry(loc=loc))

    deduped_entries = _deduplicate_urls(entries)

    root = ET.Element("urlset", xmlns=SITEMAP_NS)
    for entry in deduped_entries:
        location = entry.loc
        lastmod_value = entry.lastmod
        url_el = ET.SubElement(root, "url")
        loc_el = ET.SubElement(url_el, "loc")
        loc_el.text = location
        if lastmod_value:
            lastmod_el = ET.SubElement(url_el, "lastmod")
            formatted = _format_lastmod(lastmod_value)
            if formatted:
                lastmod_el.text = formatted
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def get_base_url(request: Request) -> str:
    base = os.getenv("NEXT_PUBLIC_BASE_URL", "").strip()
    if base:
        return base.rstrip("/")
    return f"{request.url.scheme}://{request.url.netloc}"


def apply_base_url(request: Request, absolute_url: str) -> str:
    base = get_base_url(request)
    parsed = urlsplit(absolute_url)
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{base}{path}{query}"


def _arxiv_md_url_builder(request: Request, value: str) -> list[str]:
    target_url = str(request.url_for("get_arxiv_md", id_or_hash=value))
    return [apply_base_url(request, target_url)]


def _pubmed_md_url_builder(request: Request, value: str) -> list[str]:
    target_url = str(request.url_for("get_pubmed_md", article_id=value))
    return [apply_base_url(request, target_url)]


def _arxiv_paper_url_builder(request: Request, value: str) -> list[str]:
    base = get_base_url(request)
    return [f"{base}/paper/{value}"]


DATASETS: dict[str, SitemapDataset] = {
    "arxiv-md": SitemapDataset(
        key="arxiv-md",
        table="ts_arxiv",
        id_column="ts_arxiv.id",
        value_select="ts_arxiv.hash AS value",
        allowed_chars=frozenset("0123456789"),
        url_builder=_arxiv_md_url_builder,
        value_alias="value",
        order_expression="ts_arxiv.id",
        base_filters=("ts_arxiv.ready = TRUE",),
        lastmod_expression="ts_arxiv.updated_at",
    ),
    "arxiv-paper": SitemapDataset(
        key="arxiv-paper",
        table="ts_arxiv",
        id_column="ts_arxiv.id",
        value_select="ts_arxiv.paper_id AS value",
        allowed_chars=frozenset("0123456789"),
        url_builder=_arxiv_paper_url_builder,
        value_alias="value",
        order_expression="ts_arxiv.id",
        base_filters=("ts_arxiv.ready = TRUE",),
        lastmod_expression="ts_arxiv.updated_at",
    ),
    "pubmed-md": SitemapDataset(
        key="pubmed-md",
        table="pubmed.ts_pubmed_articles",
        id_column="pubmed.ts_pubmed_articles.article_id",
        value_select="(pubmed.ts_pubmed_articles.article_uuid::text) AS value",
        allowed_chars=frozenset("0123456789"),
        url_builder=_pubmed_md_url_builder,
        value_alias="value",
        order_expression="pubmed.ts_pubmed_articles.article_id",
        base_filters=("pubmed.ts_pubmed_articles.ready = TRUE",),
        lastmod_expression="pubmed.ts_pubmed_articles.ingest_ts",
    ),
}


def get_dataset(dataset_key: str) -> SitemapDataset:
    dataset = DATASETS.get(dataset_key)
    if not dataset:
        raise HTTPException(status_code=404, detail=f"Unknown sitemap dataset '{dataset_key}'.")
    return dataset
