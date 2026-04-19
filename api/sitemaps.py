import os
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable, Iterable, Literal, Sequence
from urllib.parse import quote, urlsplit

from fastapi import HTTPException, Request

from lib.db import execute_query
from lib.schema import table_name
from lib.stage import DOCUMENT_STAGE_FETCHED

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
MAX_URLS_PER_SITEMAP = 1000
ARXIV_TABLE = table_name('data_arxiv')
PUBMED_TABLE = table_name('data_pubmed')
POLICY_CA_TABLE = table_name('data_policy_ca')


async def _run_query(sql: str, values: list) -> list[dict]:
    return await execute_query(sql, values)


def _format_lastmod(value: datetime | date | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    return value.isoformat()


def _is_newer(
    candidate: datetime | date | None, current: datetime | date | None
) -> bool:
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
    if dataset.prefix_mode == "hex_uuid":
        return dataset.prefix_length or 32
    if dataset.prefix_mode == "text":
        where_clause = _build_where_clause(dataset)
        sql = (
            f"SELECT MAX(CHAR_LENGTH(CAST({dataset.id_column} AS text))) "
            f"AS max_identifier FROM {dataset.table}"
        )
        if where_clause != "1=1":
            sql += f" WHERE {where_clause}"
        rows = await _run_query(sql, [])
        if not rows:
            return 0
        return int(rows[0].get("max_identifier") or 0)

    where_clause = _build_where_clause(dataset)
    sql = f"SELECT MAX({dataset.id_column}) AS max_identifier FROM {dataset.table}"
    if where_clause != "1=1":
        sql += f" WHERE {where_clause}"
    rows = await _run_query(sql, [])
    if not rows:
        return 0
    max_identifier = rows[0].get("max_identifier")
    if max_identifier is None:
        return 0
    return len(str(int(max_identifier)))


def _format_uuid_from_hex(hex_value: str) -> str:
    return (
        f"{hex_value[0:8]}-{hex_value[8:12]}-{hex_value[12:16]}-"
        f"{hex_value[16:20]}-{hex_value[20:32]}"
    )


def _uuid_bounds_for_hex_prefix(prefix: str) -> tuple[str, str] | None:
    if not prefix or len(prefix) > 32:
        return None
    lower_hex = prefix + ("0" * (32 - len(prefix)))
    upper_hex = prefix + ("f" * (32 - len(prefix)))
    return _format_uuid_from_hex(lower_hex), _format_uuid_from_hex(upper_hex)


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


def _build_range_clause(
    dataset: "SitemapDataset", ranges: Sequence[tuple[int, int]]
) -> tuple[str, list[int]]:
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
    id_column: str  # e.g. "<schema>.data_arxiv.id"
    value_select: str  # e.g. "<schema>.data_arxiv.id::text AS value"
    allowed_chars: frozenset[str]
    url_builder: Callable[[Request, str, str], list[str]]
    value_alias: str = "value"
    order_expression: str | None = None
    base_filters: tuple[str, ...] = ()
    lastmod_expression: str | None = None
    lastmod_alias: str = "lastmod"
    prefix_mode: Literal["numeric", "hex_uuid", "text"] = "numeric"
    prefix_length: int | None = None
    child_discovery_mode: Literal["aggregate", "probe_each_child"] = (
        "aggregate"
    )
    child_lastmod_probe_max_prefix_length: int | None = None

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


def _has_invalid_leading_zero(dataset: SitemapDataset, prefix: str) -> bool:
    return dataset.prefix_mode == "numeric" and bool(prefix) and prefix.startswith("0")


async def dataset_exact_lastmod(
    dataset: SitemapDataset, prefix: str
) -> tuple[bool, datetime | date | None]:
    if not prefix or _has_invalid_leading_zero(dataset, prefix):
        return False, None

    values: list[str | int]
    if dataset.prefix_mode == "numeric":
        where_clause = _build_where_clause(dataset, f"{dataset.id_column} = %s")
        values = [int(prefix)]
    elif dataset.prefix_mode == "hex_uuid":
        max_digits = await _get_max_digits(dataset)
        if len(prefix) != max_digits:
            return False, None
        where_clause = _build_where_clause(dataset, f"{dataset.id_column} = %s::uuid")
        values = [_format_uuid_from_hex(prefix)]
    else:
        where_clause = _build_where_clause(
            dataset,
            f"CAST({dataset.id_column} AS text) = %s",
        )
        values = [prefix]

    if dataset.lastmod_expression:
        sql = (
            f"SELECT {dataset.lastmod_expression} AS {dataset.lastmod_alias} "
            f"FROM {dataset.table} "
            f"WHERE {where_clause} "
            "LIMIT 1"
        )
    else:
        sql = (
            f"SELECT 1 AS exists_flag FROM {dataset.table} WHERE {where_clause} LIMIT 1"
        )
    rows = await _run_query(sql, values)
    if not rows:
        return False, None
    lastmod = rows[0].get(dataset.lastmod_alias) if dataset.lastmod_expression else None
    return True, lastmod


async def _prefix_has_matches(
    dataset: SitemapDataset, prefix: str, max_digits: int
) -> bool:
    if _has_invalid_leading_zero(dataset, prefix):
        return False

    if dataset.prefix_mode == 'numeric':
        ranges = _compute_prefix_ranges(prefix, max_digits)
        if not ranges:
            return False
        range_clause, params = _build_range_clause(dataset, ranges)
    elif dataset.prefix_mode == 'hex_uuid':
        if not prefix or len(prefix) > max_digits:
            return False
        uuid_bounds = _uuid_bounds_for_hex_prefix(prefix)
        if not uuid_bounds:
            return False
        lower_uuid, upper_uuid = uuid_bounds
        range_clause = f'({dataset.id_column} BETWEEN %s::uuid AND %s::uuid)'
        params = [lower_uuid, upper_uuid]
    else:
        if not prefix or len(prefix) > max_digits:
            return False
        range_clause = f'CAST({dataset.id_column} AS text) LIKE %s'
        params = [f'{prefix}%']

    where_clause = _build_where_clause(dataset, range_clause)
    sql = (
        'SELECT 1 '
        f'FROM {dataset.table} '
        f'WHERE {where_clause} '
        'LIMIT 1'
    )
    rows = await _run_query(sql, params)
    return bool(rows)


async def _prefix_latest_lastmod(
    dataset: SitemapDataset, prefix: str
) -> datetime | date | None:
    if not dataset.lastmod_expression:
        return None
    if _has_invalid_leading_zero(dataset, prefix):
        return None

    prefix_length = len(prefix)
    if prefix_length == 0:
        return None

    prefix_expression = (
        f'SUBSTRING(CAST({dataset.id_column} AS text) FROM 1 FOR {prefix_length})'
    )
    where_clause = _build_where_clause(dataset, f'{prefix_expression} = %s')
    sql = (
        f'SELECT MAX({dataset.lastmod_expression}) AS {dataset.lastmod_alias} '
        f'FROM {dataset.table} '
        f'WHERE {where_clause}'
    )
    rows = await _run_query(sql, [prefix])
    if not rows:
        return None
    return rows[0].get(dataset.lastmod_alias)


async def dataset_child_characters(
    dataset: SitemapDataset, prefix: str
) -> list[SitemapChild]:
    max_digits = await _get_max_digits(dataset)
    if max_digits == 0:
        return []
    if len(prefix) >= max_digits:
        return []

    allowed_child_chars = [
        char
        for char in sorted(dataset.allowed_chars)
        if not _has_invalid_leading_zero(dataset, prefix + char)
    ]
    if not allowed_child_chars:
        return []

    where_clauses: list[str] = []
    where_params: list[str | int] = []

    if dataset.prefix_mode == "numeric":
        if prefix:
            ranges = _compute_prefix_ranges(prefix, max_digits)
            if not ranges:
                return []
            range_clause, range_params = _build_range_clause(dataset, ranges)
            where_clauses.append(range_clause)
            where_params.extend(range_params)
        char_expression = (
            f"SUBSTRING(CAST({dataset.id_column} AS text) FROM %s FOR 1)"
        )
        length_expression = f"CHAR_LENGTH(CAST({dataset.id_column} AS text))"
    elif dataset.prefix_mode == "hex_uuid":
        if prefix:
            uuid_bounds = _uuid_bounds_for_hex_prefix(prefix)
            if not uuid_bounds:
                return []
            lower_uuid, upper_uuid = uuid_bounds
            range_clause = f"({dataset.id_column} BETWEEN %s::uuid AND %s::uuid)"
            where_clauses.append(range_clause)
            where_params.extend([lower_uuid, upper_uuid])
        hex_text = f"REPLACE(CAST({dataset.id_column} AS text), '-', '')"
        char_expression = f"SUBSTRING({hex_text} FROM %s FOR 1)"
        length_expression = f"CHAR_LENGTH({hex_text})"
    else:
        if prefix:
            where_clauses.append(f"CAST({dataset.id_column} AS text) LIKE %s")
            where_params.append(f'{prefix}%')
        char_expression = (
            f"SUBSTRING(CAST({dataset.id_column} AS text) FROM %s FOR 1)"
        )
        length_expression = f"CHAR_LENGTH(CAST({dataset.id_column} AS text))"

    child_prefix_length = len(prefix) + 1
    use_probe_each_child = (
        dataset.child_discovery_mode == 'probe_each_child'
        and (
            dataset.child_lastmod_probe_max_prefix_length is None
            or child_prefix_length <= dataset.child_lastmod_probe_max_prefix_length
        )
    )
    if use_probe_each_child:
        children: list[SitemapChild] = []
        for char in allowed_child_chars:
            child_prefix = prefix + char
            if dataset.lastmod_expression:
                lastmod = await _prefix_latest_lastmod(dataset, child_prefix)
                if lastmod is not None:
                    children.append(SitemapChild(char=char, lastmod=lastmod))
                continue
            if await _prefix_has_matches(dataset, child_prefix, max_digits):
                children.append(SitemapChild(char=char, lastmod=None))
        return children

    where_clause = _build_where_clause(dataset, *where_clauses)
    allowed_placeholders = ", ".join(["%s"] * len(allowed_child_chars))
    child_position = len(prefix) + 1
    min_length = len(prefix)

    if dataset.lastmod_expression:
        sql = (
            "SELECT child_char, MAX(lastmod_value) AS "
            f"{dataset.lastmod_alias} "
            "FROM ("
            f"SELECT {char_expression} AS child_char, "
            f"{dataset.lastmod_expression} AS lastmod_value "
            f"FROM {dataset.table} "
            f"WHERE {where_clause} "
            f"AND {length_expression} > %s"
            ") AS child_rows "
            f"WHERE child_char IN ({allowed_placeholders}) "
            "GROUP BY child_char "
            "ORDER BY child_char"
        )
        params: list[str | int] = [child_position]
        params.extend(where_params)
        params.append(min_length)
        params.extend(allowed_child_chars)
        rows = await _run_query(sql, params)
        return [
            SitemapChild(char=row["child_char"], lastmod=row.get(dataset.lastmod_alias))
            for row in rows
            if row.get("child_char")
        ]

    sql = (
        "SELECT DISTINCT child_char "
        "FROM ("
        f"SELECT {char_expression} AS child_char "
        f"FROM {dataset.table} "
        f"WHERE {where_clause} "
        f"AND {length_expression} > %s"
        ") AS child_rows "
        f"WHERE child_char IN ({allowed_placeholders}) "
        "ORDER BY child_char"
    )
    params = [child_position]
    params.extend(where_params)
    params.append(min_length)
    params.extend(allowed_child_chars)
    rows = await _run_query(sql, params)
    return [
        SitemapChild(char=row["child_char"], lastmod=None)
        for row in rows
        if row.get("child_char")
    ]


async def dataset_values(dataset: SitemapDataset, prefix: str) -> list[SitemapValue]:
    if not prefix:
        raise HTTPException(
            status_code=400, detail="Prefix is required for URL sitemap."
        )

    order_expr = dataset.order_expression or dataset.value_alias
    if _has_invalid_leading_zero(dataset, prefix):
        return []

    values: list[str | int]
    if dataset.prefix_mode == "numeric":
        where_clause = _build_where_clause(dataset, f"{dataset.id_column} = %s")
        values = [int(prefix)]
    elif dataset.prefix_mode == "hex_uuid":
        max_digits = await _get_max_digits(dataset)
        if len(prefix) != max_digits:
            return []
        where_clause = _build_where_clause(dataset, f"{dataset.id_column} = %s::uuid")
        values = [_format_uuid_from_hex(prefix)]
    else:
        where_clause = _build_where_clause(
            dataset,
            f"CAST({dataset.id_column} AS text) = %s",
        )
        values = [prefix]

    lastmod_select = ""
    if dataset.lastmod_expression:
        lastmod_select = f", {dataset.lastmod_expression} AS {dataset.lastmod_alias}"
    sql = (
        f"SELECT {dataset.value_select} "
        f"{lastmod_select} "
        f"FROM {dataset.table} "
        f"WHERE {where_clause} "
        f"ORDER BY {order_expr} "
        f"LIMIT {MAX_URLS_PER_SITEMAP + 1}"
    )
    rows = await _run_query(sql, values)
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


async def dataset_prefix_values(
    dataset: SitemapDataset, prefix: str
) -> tuple[list[SitemapValue], bool]:
    if _has_invalid_leading_zero(dataset, prefix):
        return [], False
    max_digits = await _get_max_digits(dataset)

    if dataset.prefix_mode == "numeric":
        ranges = _compute_prefix_ranges(prefix, max_digits)
        if not ranges:
            return [], False
        range_clause, params = _build_range_clause(dataset, ranges)
    elif dataset.prefix_mode == "hex_uuid":
        if not prefix or len(prefix) > max_digits:
            return [], False
        uuid_bounds = _uuid_bounds_for_hex_prefix(prefix)
        if not uuid_bounds:
            return [], False
        lower_uuid, upper_uuid = uuid_bounds
        range_clause = f"({dataset.id_column} BETWEEN %s::uuid AND %s::uuid)"
        params = [lower_uuid, upper_uuid]
    else:
        if not prefix or len(prefix) > max_digits:
            return [], False
        range_clause = f"CAST({dataset.id_column} AS text) LIKE %s"
        params = [f'{prefix}%']

    order_expr = dataset.order_expression or dataset.value_alias
    where_clause = _build_where_clause(dataset, range_clause)
    probe_sql = (
        'SELECT 1 '
        f'FROM {dataset.table} '
        f'WHERE {where_clause} '
        f'LIMIT {MAX_URLS_PER_SITEMAP + 1}'
    )
    probe_rows = await _run_query(probe_sql, params)
    if len(probe_rows) > MAX_URLS_PER_SITEMAP:
        return [], True

    lastmod_select = ''
    if dataset.lastmod_expression:
        lastmod_select = (
            f', {dataset.lastmod_expression} AS {dataset.lastmod_alias}'
        )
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


def arxiv_document_url_builder(
    request: Request,
    source: str,
    value: str,
) -> list[str]:
    del source
    base = get_base_url(request)
    return [f"{base}/documents/arxiv:{quote(value, safe='')}"]


def document_url_builder(request: Request, source: str, value: str) -> list[str]:
    base = get_base_url(request)
    if source == 'pubmed':
        return [f"{base}/documents/pubmed:PMC{quote(value, safe='')}"]
    return [f"{base}/documents/{source}:hash:{value}"]


def policy_document_url_builder(request: Request, source: str, value: str) -> list[str]:
    del source
    base = get_base_url(request)
    return [f"{base}/documents/policy:us-ca:{value}"]


DATASETS: dict[str, SitemapDataset] = {
    "arxiv": SitemapDataset(
        key="arxiv",
        table=ARXIV_TABLE,
        id_column=f"{ARXIV_TABLE}.id",
        value_select=f"{ARXIV_TABLE}.id::text AS value",
        allowed_chars=frozenset("0123456789abcdefghijklmnopqrstuvwxyz-./"),
        url_builder=arxiv_document_url_builder,
        value_alias="value",
        order_expression=f"{ARXIV_TABLE}.id",
        base_filters=(
            f"{ARXIV_TABLE}.stage > {DOCUMENT_STAGE_FETCHED}",
        ),
        lastmod_expression=f"{ARXIV_TABLE}.updated_at",
        prefix_mode="text",
    ),
    "pubmed": SitemapDataset(
        key="pubmed",
        table=PUBMED_TABLE,
        id_column=f"{PUBMED_TABLE}.pmcid",
        value_select=f"{PUBMED_TABLE}.pmcid::text AS value",
        allowed_chars=frozenset("0123456789"),
        url_builder=document_url_builder,
        value_alias="value",
        order_expression=f"{PUBMED_TABLE}.pmcid",
        base_filters=(f"{PUBMED_TABLE}.stage > 0",),
        lastmod_expression=f"{PUBMED_TABLE}.ingest_ts",
        prefix_mode="text",
        child_discovery_mode="probe_each_child",
        child_lastmod_probe_max_prefix_length=3,
    ),
    "policy_ca": SitemapDataset(
        key="policy_ca",
        table=POLICY_CA_TABLE,
        id_column=f"{POLICY_CA_TABLE}.id",
        value_select=f"({POLICY_CA_TABLE}.id::text) AS value",
        allowed_chars=frozenset("0123456789abcdef"),
        url_builder=policy_document_url_builder,
        value_alias="value",
        order_expression=f"{POLICY_CA_TABLE}.id",
        lastmod_expression=f"{POLICY_CA_TABLE}.extracted_at",
        prefix_mode="hex_uuid",
        prefix_length=32,
    ),
}


def get_dataset(dataset_key: str) -> SitemapDataset:
    dataset = DATASETS.get(dataset_key)
    if not dataset:
        raise HTTPException(
            status_code=404, detail=f"Unknown sitemap dataset '{dataset_key}'."
        )
    return dataset
