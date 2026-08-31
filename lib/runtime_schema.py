"""Runtime schema verification helpers.

Schema creation belongs to bootstrap SQL, not request or worker paths.  These
helpers only verify that required relations/columns exist before the service
starts accepting work.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from lib.db import execute_query


@dataclass(frozen=True)
class RequiredColumn:
    schema_name: str
    table_name: str
    column_name: str


VERIFY_REQUIRED_RELATIONS_SQL = """
WITH required(name) AS (
    SELECT UNNEST(%s::text[])
)
SELECT name
FROM required
WHERE to_regclass(name) IS NULL
ORDER BY name
""".strip()


VERIFY_REQUIRED_COLUMNS_SQL = """
WITH required(schema_name, table_name, column_name) AS (
    SELECT *
    FROM UNNEST(%s::text[], %s::text[], %s::text[])
),
existing_columns AS (
    SELECT table_schema, table_name, column_name
    FROM information_schema.columns
)
SELECT
    required.schema_name,
    required.table_name,
    required.column_name
FROM required
LEFT JOIN existing_columns ON
    existing_columns.table_schema = required.schema_name
    AND existing_columns.table_name = required.table_name
    AND existing_columns.column_name = required.column_name
WHERE existing_columns.column_name IS NULL
ORDER BY
    required.schema_name,
    required.table_name,
    required.column_name
""".strip()


async def verify_required_relations(
    relation_names: Sequence[str],
    *,
    label: str = 'runtime schema',
) -> None:
    """Fail if any required database relation is missing."""
    unique_names = list(dict.fromkeys(relation_names))
    if not unique_names:
        return

    rows = await execute_query(
        VERIFY_REQUIRED_RELATIONS_SQL,
        (unique_names,),
        access_mode='primary',
    )
    if rows:
        missing = ', '.join(str(row['name']) for row in rows)
        raise RuntimeError(f'Missing required {label} relations: {missing}')


async def verify_required_columns(
    columns: Sequence[RequiredColumn],
    *,
    label: str = 'runtime schema',
) -> None:
    """Fail if any required database column is missing."""
    unique_columns = list(dict.fromkeys(columns))
    if not unique_columns:
        return

    rows = await execute_query(
        VERIFY_REQUIRED_COLUMNS_SQL,
        (
            [column.schema_name for column in unique_columns],
            [column.table_name for column in unique_columns],
            [column.column_name for column in unique_columns],
        ),
        access_mode='primary',
    )
    if rows:
        missing = ', '.join(
            f"{row['schema_name']}.{row['table_name']}.{row['column_name']}"
            for row in rows
        )
        raise RuntimeError(f'Missing required {label} columns: {missing}')


async def verify_runtime_schema(
    *,
    relation_names: Sequence[str],
    columns: Sequence[RequiredColumn] = (),
    label: str = 'runtime schema',
) -> None:
    await verify_required_relations(relation_names, label=label)
    await verify_required_columns(columns, label=label)


__all__ = [
    'RequiredColumn',
    'verify_required_columns',
    'verify_required_relations',
    'verify_runtime_schema',
]
