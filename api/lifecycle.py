"""Shared API resource lifecycle helpers."""

import logging
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from lib.db import (
    clean_db,
    execute_query_on_all_read_pools,
    index_name,
    init_db,
    table_name,
)
from lib.reranker import ensure_reranker_ready
from lib.runtime_schema import RequiredColumn, verify_runtime_schema
from lib.upstream import initialize_upstream_egress_identity


logger = logging.getLogger(__name__)

REQUIRED_II42_VERSION = '0.2.5'
II42_BASE_RELOPTIONS = {
    'sae': 'true',
    'consistency': 'eventual',
    'runtime_precision': 'fp16',
    'semantic_impact_precision': 'u8',
    'semantic_alpha_mass': '0.5',
}
REQUIRED_II42_QUERY_SIGNATURES = (
    'ii42_query(regclass,text)',
    'ii42_query(regclass,text,text[],real[])',
    'ii42_query(regclass,text,text[],real[],jsonb,integer)',
    'ii42_query(regclass,text,tid[],integer)',
)


@dataclass(frozen=True)
class II42IndexContract:
    definition_fragment: str
    predicate_columns: tuple[str, ...]
    reloptions: dict[str, str]


API_RUNTIME_RELATIONS = (
    table_name('agent_sessions'),
    table_name('agent_history'),
    table_name('agent_tasks'),
    table_name('user_keys'),
    table_name('user_usage'),
    table_name('user_usage_limits'),
    table_name('sys_cache'),
    table_name('sys_chunks'),
    table_name('sys_md_queue'),
    table_name('sys_locks'),
    index_name('agent_sessions__session_id__idx'),
    index_name('agent_sessions__created_at__idx'),
    index_name('agent_sessions__updated_at__idx'),
    index_name('agent_sessions__topic__idx'),
    index_name('agent_history__session_id__idx'),
    index_name('agent_history__created_at__idx'),
    index_name('agent_history__token__idx'),
    index_name('agent_tasks__owner_context_last_updated__idx'),
    index_name('agent_tasks__owner_status_last_updated__idx'),
    index_name('agent_tasks__updated_at__idx'),
    index_name('user_keys__user_sub__idx'),
    index_name('user_keys__active__idx'),
    index_name('user_keys__key_prefix__idx'),
    index_name('user_usage__period_start__idx'),
    index_name('sys_cache__query__uidx'),
    index_name('sys_cache__touched_at__idx'),
    index_name('sys_chunks__document_id__idx'),
    index_name('sys_chunks__chunk_id__idx'),
    index_name('sys_chunks__document_id_chunk_id__uidx'),
    index_name('sys_chunks__updated_at__idx'),
    index_name('sys_md_queue__dataset_priority_requested__idx'),
)
API_RUNTIME_COLUMNS = (
    RequiredColumn('commons', 'agent_tasks', 'owner'),
    RequiredColumn('commons', 'agent_tasks', 'task_id'),
    RequiredColumn('commons', 'agent_tasks', 'context_id'),
    RequiredColumn('commons', 'agent_tasks', 'status'),
    RequiredColumn('commons', 'agent_tasks', 'last_updated'),
    RequiredColumn('commons', 'agent_tasks', 'task_data'),
    RequiredColumn('commons', 'agent_tasks', 'updated_at'),
    RequiredColumn('commons', 'sys_locks', 'last_owner'),
)


II42_READINESS_SQL = """
WITH required(index_name) AS (
    SELECT UNNEST(%s::text[])
),
query_api AS MATERIALIZED (
    SELECT
        COALESCE(
            BOOL_AND(
                function_oid IS NOT NULL
                AND HAS_FUNCTION_PRIVILEGE(function_oid, 'EXECUTE')
            ),
            FALSE
        ) AS ready,
        COALESCE(
            ARRAY_AGG(signature ORDER BY signature) FILTER (
                WHERE function_oid IS NULL
                   OR NOT COALESCE(
                       HAS_FUNCTION_PRIVILEGE(function_oid, 'EXECUTE'),
                       FALSE
                   )
            ),
            ARRAY[]::text[]
        ) AS missing_signatures
    FROM (
        SELECT
            signature,
            TO_REGPROCEDURE(signature) AS function_oid
        FROM UNNEST(%s::text[]) AS required_api(signature)
    ) AS resolved_api
),
resolved AS (
    SELECT index_name, to_regclass(index_name) AS index_oid
    FROM required
)
SELECT
    resolved.index_name,
    resolved.index_oid IS NOT NULL AS exists,
    index_meta.indisvalid AS valid,
    index_meta.indisready AS ready,
    index_class.reloptions,
    pg_get_indexdef(resolved.index_oid) AS index_definition,
    pg_get_expr(index_meta.indpred, index_meta.indrelid) AS predicate,
    (
        SELECT extversion
        FROM pg_extension
        WHERE extname = 'ii42'
    ) AS extension_version,
    query_api.ready AS query_api_ready,
    query_api.missing_signatures AS missing_query_signatures,
    (status.payload->>'query_ready')::boolean AS query_ready,
    status.payload->>'blocker' AS blocker
FROM resolved
CROSS JOIN query_api
LEFT JOIN pg_class AS index_class
    ON index_class.oid = resolved.index_oid
LEFT JOIN pg_index AS index_meta
    ON index_meta.indexrelid = resolved.index_oid
LEFT JOIN LATERAL (
    SELECT ii42_index_status(resolved.index_oid) AS payload
    WHERE resolved.index_oid IS NOT NULL
) AS status ON TRUE
ORDER BY resolved.index_name
""".strip()


def required_ii42_indexes() -> list[str]:
    return sorted(required_ii42_contracts())


def _ii42_reloptions(*, field_aware: bool = False) -> dict[str, str]:
    options = dict(II42_BASE_RELOPTIONS)
    if field_aware:
        options['field_aware'] = 'true'
    return options


def required_ii42_contracts() -> dict[str, II42IndexContract]:
    from lib.arxiv import ARXIV_TITLE_ABSTRACT_II42_INDEX_NAME
    from lib.policy import POLICY_CORPORA
    from lib.pubmed import PUBMED_TITLE_ABSTRACT_II42_INDEX_NAME

    contracts = {
        ARXIV_TITLE_ABSTRACT_II42_INDEX_NAME: II42IndexContract(
            definition_fragment=(
                'USING ii42 (title, abstract)'
            ),
            predicate_columns=('title', 'abstract'),
            reloptions=_ii42_reloptions(field_aware=True),
        ),
        PUBMED_TITLE_ABSTRACT_II42_INDEX_NAME: II42IndexContract(
            definition_fragment=(
                'USING ii42 (title, abstract)'
            ),
            predicate_columns=('title', 'abstract'),
            reloptions=_ii42_reloptions(field_aware=True),
        ),
        index_name('sys_chunks__content__bm25_idx'): II42IndexContract(
            definition_fragment='USING ii42 (content)',
            predicate_columns=('content',),
            reloptions=_ii42_reloptions(),
        ),
    }
    for corpus in POLICY_CORPORA:
        contracts[corpus.doc_ii42_index] = II42IndexContract(
            definition_fragment='USING ii42 (title, description)',
            predicate_columns=('title', 'description'),
            reloptions=_ii42_reloptions(field_aware=True),
        )
        contracts[corpus.chunk_ii42_index] = II42IndexContract(
            definition_fragment='USING ii42 (content)',
            predicate_columns=('content',),
            reloptions=_ii42_reloptions(),
        )
    return contracts


def _parse_reloptions(value: object) -> dict[str, str]:
    if not value:
        return {}
    if isinstance(value, str):
        raw_options = value.strip('{}').split(',')
    else:
        raw_options = list(value)
    options: dict[str, str] = {}
    for raw_option in raw_options:
        key, separator, option_value = str(raw_option).partition('=')
        if separator:
            options[key] = option_value
    return options


def _contract_problems(
    row: dict,
    contract: II42IndexContract,
) -> list[str]:
    problems: list[str] = []
    if row.get('extension_version') != REQUIRED_II42_VERSION:
        problems.append(
            f"extension={row.get('extension_version') or 'missing'}"
        )
    if not row.get('valid'):
        problems.append('invalid')
    if not row.get('ready'):
        problems.append('not-ready')
    if not row.get('query_ready'):
        problems.append(f"blocker={row.get('blocker') or 'not-query-ready'}")

    definition = row.get('index_definition') or ''
    if contract.definition_fragment not in definition:
        problems.append('definition-mismatch')
    predicate = row.get('predicate') or ''
    if not predicate or any(
        column not in predicate
        for column in contract.predicate_columns
    ):
        problems.append('predicate-mismatch')

    actual_options = _parse_reloptions(row.get('reloptions'))
    mismatched_options = [
        f'{key}={actual_options.get(key) or "missing"}'
        for key, expected in contract.reloptions.items()
        if not _reloption_matches(key, actual_options.get(key), expected)
    ]
    if mismatched_options:
        problems.append('reloptions(' + ','.join(mismatched_options) + ')')
    return problems


def _reloption_matches(key: str, actual: str | None, expected: str) -> bool:
    if actual is None:
        return False
    if key == 'semantic_alpha_mass':
        # pg_class.reloptions preserves SQL spelling (0.50 versus 0.5).
        # Compare the numeric contract without weakening value validation.
        try:
            return Decimal(actual) == Decimal(expected)
        except InvalidOperation:
            return False
    return actual == expected


async def ensure_ii42_indexes_ready() -> None:
    contracts = required_ii42_contracts()
    indexes = sorted(contracts)
    node_results = await execute_query_on_all_read_pools(
        II42_READINESS_SQL,
        (indexes, list(REQUIRED_II42_QUERY_SIGNATURES)),
    )
    problems: list[str] = []
    for node in node_results:
        node_label = node['node_label']
        rows = node['rows']
        if rows and not rows[0].get('query_api_ready'):
            missing = rows[0].get('missing_query_signatures') or []
            problems.append(
                f'{node_label} query-api('
                + ','.join(str(signature) for signature in missing)
                + ')'
            )
        seen_indexes: set[str] = set()
        for row in rows:
            current_index = row.get('index_name')
            seen_indexes.add(current_index)
            exists = row.get('exists')
            contract = contracts.get(current_index)
            if exists and contract:
                contract_issues = _contract_problems(row, contract)
            else:
                contract_issues = [f"blocker={row.get('blocker') or 'missing'}"]
            if not contract_issues:
                continue
            problems.append(
                f'{node_label} {current_index} '
                + ','.join(contract_issues)
            )
        for missing_index in sorted(set(indexes) - seen_indexes):
            problems.append(f'{node_label} {missing_index} missing-result')
    if problems:
        detail = '; '.join(problems)
        raise RuntimeError(
            f'II42 query contract or indexes are not ready: {detail}'
        )


async def verify_api_runtime_schema() -> None:
    await verify_runtime_schema(
        relation_names=API_RUNTIME_RELATIONS,
        columns=API_RUNTIME_COLUMNS,
        label='API runtime schema',
    )


async def init() -> None:
    logger.info('Validating reranker configuration...')
    ensure_reranker_ready()
    logger.info('Initializing upstream egress identity...')
    await initialize_upstream_egress_identity()
    logger.info('Initializing PostgreSQL connection pools...')
    await init_db(application_name=f'api@{os.getpid()}')
    logger.info('Validating II42 query contract and indexes...')
    await ensure_ii42_indexes_ready()
    logger.info('Validating API runtime schema...')
    await verify_api_runtime_schema()
    logger.info('Shared resources ready.')


async def clean() -> None:
    logger.info('Shutting down shared resources...')
    await clean_db()


__all__ = [
    'clean',
    'ensure_ii42_indexes_ready',
    'init',
    'required_ii42_contracts',
    'required_ii42_indexes',
    'verify_api_runtime_schema',
]
