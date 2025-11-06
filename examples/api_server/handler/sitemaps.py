import asyncio
import os
from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from handler.db import execute_query

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
MAX_URLS_PER_SITEMAP = 1000


def _escape_like(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


async def _run_query(sql: str, values: list) -> list[dict]:
    return await asyncio.to_thread(execute_query, sql, values)


def _build_where_clause(dataset: "SitemapDataset", *clauses: str) -> str:
    filters: list[str] = list(dataset.base_filters)
    filters.extend(clause for clause in clauses if clause)
    return " AND ".join(filters) if filters else "1=1"


@dataclass(frozen=True)
class SitemapDataset:
    key: str
    table: str
    value_select: str  # e.g. "ts_arxiv.hash AS value"
    filter_expression: str  # e.g. "lower(ts_arxiv.hash)"
    allowed_chars: frozenset[str]
    url_builder: Callable[[Request, str], list[str]]
    value_alias: str = "value"
    order_expression: str | None = None
    base_filters: tuple[str, ...] = ()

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


async def dataset_has_exact_match(dataset: SitemapDataset, prefix: str) -> bool:
    if not prefix:
        return False
    where_clause = _build_where_clause(dataset, f"{dataset.filter_expression} = %s")
    sql = f"SELECT 1 FROM {dataset.table} WHERE {where_clause} LIMIT 1"
    rows = await _run_query(sql, [prefix])
    return bool(rows)


async def dataset_child_characters(dataset: SitemapDataset, prefix: str) -> list[str]:
    pattern = _escape_like(prefix) + "%"
    where_clause = _build_where_clause(
        dataset,
        f"{dataset.filter_expression} LIKE %s ESCAPE '\\'",
        f"LENGTH({dataset.filter_expression}) > %s",
    )
    sql = (
        "SELECT DISTINCT SUBSTRING(" + dataset.filter_expression + " FROM %s + 1 FOR 1) AS next_char "
        f"FROM {dataset.table} "
        f"WHERE {where_clause} "
        "ORDER BY 1"
    )
    rows = await _run_query(sql, [len(prefix), pattern, len(prefix)])
    return [
        row["next_char"]
        for row in rows
        if row.get("next_char") and row["next_char"] in dataset.allowed_chars
    ]


async def dataset_values(dataset: SitemapDataset, prefix: str) -> list[str]:
    if not prefix:
        raise HTTPException(status_code=400, detail="Prefix is required for URL sitemap.")

    order_expr = dataset.order_expression or dataset.value_alias
    where_clause = _build_where_clause(dataset, f"{dataset.filter_expression} = %s")
    sql = (
        f"SELECT {dataset.value_select} "
        f"FROM {dataset.table} "
        f"WHERE {where_clause} "
        f"ORDER BY {order_expr} "
        f"LIMIT {MAX_URLS_PER_SITEMAP + 1}"
    )
    rows = await _run_query(sql, [prefix])
    if len(rows) > MAX_URLS_PER_SITEMAP:
        raise HTTPException(
            status_code=409,
            detail=(
                "Too many URLs for prefix; request a deeper prefix to stay within sitemap limits."
            ),
        )
    return [str(row.get(dataset.value_alias)) for row in rows if row.get(dataset.value_alias)]


async def dataset_prefix_values(dataset: SitemapDataset, prefix: str) -> tuple[list[str], bool]:
    pattern = _escape_like(prefix) + "%"
    order_expr = dataset.order_expression or dataset.value_alias
    where_clause = _build_where_clause(dataset, f"{dataset.filter_expression} LIKE %s ESCAPE '\\'")
    sql = (
        f"SELECT {dataset.value_select} "
        f"FROM {dataset.table} "
        f"WHERE {where_clause} "
        f"ORDER BY {order_expr} "
        f"LIMIT {MAX_URLS_PER_SITEMAP + 1}"
    )
    rows = await _run_query(sql, [pattern])
    truncated = len(rows) > MAX_URLS_PER_SITEMAP
    if truncated:
        rows = rows[:MAX_URLS_PER_SITEMAP]
    values = [str(row.get(dataset.value_alias)) for row in rows if row.get(dataset.value_alias)]
    return values, truncated


def build_sitemap_index(locations: Iterable[str]) -> bytes:
    import xml.etree.ElementTree as ET

    root = ET.Element("sitemapindex", xmlns=SITEMAP_NS)
    for loc in locations:
        sitemap_el = ET.SubElement(root, "sitemap")
        loc_el = ET.SubElement(sitemap_el, "loc")
        loc_el.text = loc
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def build_urlset(urls: Iterable[str]) -> bytes:
    import xml.etree.ElementTree as ET

    root = ET.Element("urlset", xmlns=SITEMAP_NS)
    for loc in urls:
        url_el = ET.SubElement(root, "url")
        loc_el = ET.SubElement(url_el, "loc")
        loc_el.text = loc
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
        value_select="ts_arxiv.hash AS value",
        filter_expression="(ts_arxiv.id::text)",
        allowed_chars=frozenset("0123456789"),
        url_builder=_arxiv_md_url_builder,
        value_alias="value",
        order_expression="ts_arxiv.id",
        base_filters=("ts_arxiv.ready = TRUE",),
    ),
    "arxiv-paper": SitemapDataset(
        key="arxiv-paper",
        table="ts_arxiv",
        value_select="ts_arxiv.paper_id AS value",
        filter_expression="(ts_arxiv.id::text)",
        allowed_chars=frozenset("0123456789"),
        url_builder=_arxiv_paper_url_builder,
        value_alias="value",
        order_expression="ts_arxiv.id",
        base_filters=("ts_arxiv.ready = TRUE",),
    ),
    "pubmed-md": SitemapDataset(
        key="pubmed-md",
        table="pubmed.ts_pubmed_articles",
        value_select="(pubmed.ts_pubmed_articles.article_uuid::text) AS value",
        filter_expression="(pubmed.ts_pubmed_articles.article_id::text)",
        allowed_chars=frozenset("0123456789"),
        url_builder=_pubmed_md_url_builder,
        value_alias="value",
        order_expression="pubmed.ts_pubmed_articles.article_id",
        base_filters=("pubmed.ts_pubmed_articles.ready = TRUE",),
    ),
}


def get_dataset(dataset_key: str) -> SitemapDataset:
    dataset = DATASETS.get(dataset_key)
    if not dataset:
        raise HTTPException(status_code=404, detail=f"Unknown sitemap dataset '{dataset_key}'.")
    return dataset
