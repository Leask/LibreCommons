from __future__ import annotations

import json
import logging
import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Generic, List, Optional, Sequence, Tuple, TypeVar

import requests

from lib.env import GlobalConfig
from lib.db import execute, query
from lib.schema import SCHEMA, table_name
from lib.upstream import (
    BACKGROUND_PRIORITY,
    UpstreamBusyError,
    UpstreamGateSpec,
    run_upstream_operation,
)
from lib.utilitas import HEADERS


RecordType = TypeVar('RecordType')
OAI_PROGRESS_TABLE = table_name('sys_oai')
OAI_PROGRESS_MIGRATION_TABLE = table_name('sys_oai__cursor_migration')
DEFAULT_REQUEST_RATE_LIMIT_KEY = 'oai'


class RequestRateLimiter:
    def __init__(
        self,
        key: str,
        min_interval_seconds: float,
        *,
        priority: str = BACKGROUND_PRIORITY,
    ) -> None:
        self.key = key
        self.min_interval_seconds = min_interval_seconds
        self.priority = priority

    async def get(
        self,
        url: str,
        *,
        params: dict,
        headers: dict,
        timeout: Tuple[int, int],
    ) -> requests.Response:
        return await self.run(
            lambda: asyncio.to_thread(
                requests.get,
                url,
                params=params,
                headers=headers,
                timeout=timeout,
            )
        )

    async def run(self, operation: Callable[[], Awaitable[Any] | Any]) -> Any:
        return await run_upstream_operation(
            UpstreamGateSpec(
                self.key,
                self.min_interval_seconds,
            ),
            operation,
            priority=self.priority,
        )


_REQUEST_RATE_LIMITERS: dict[tuple[str, str], RequestRateLimiter] = {}


def get_request_rate_limiter(
    key: str,
    min_interval_seconds: float,
    *,
    priority: str = BACKGROUND_PRIORITY,
) -> RequestRateLimiter:
    cache_key = (key, priority)
    limiter = _REQUEST_RATE_LIMITERS.get(cache_key)
    if limiter is None:
        limiter = RequestRateLimiter(
            key,
            min_interval_seconds,
            priority=priority,
        )
        _REQUEST_RATE_LIMITERS[cache_key] = limiter
        return limiter
    limiter.min_interval_seconds = max(
        limiter.min_interval_seconds,
        min_interval_seconds,
    )
    return limiter


def _progress_storage_statements() -> List[str]:
    return [
        f"""
        DO $$
        BEGIN
            IF to_regclass('{OAI_PROGRESS_TABLE}') IS NOT NULL
               AND EXISTS (
                   SELECT 1
                   FROM information_schema.columns
                   WHERE table_schema = '{SCHEMA}'
                   AND table_name = 'sys_oai'
                   AND column_name = 'dataset'
               )
               AND EXISTS (
                   SELECT 1
                   FROM information_schema.columns
                   WHERE table_schema = '{SCHEMA}'
                   AND table_name = 'sys_oai'
                   AND column_name = 'harvest_date'
               )
               AND NOT EXISTS (
                   SELECT 1
                   FROM information_schema.columns
                   WHERE table_schema = '{SCHEMA}'
                   AND table_name = 'sys_oai'
                   AND column_name = 'worker'
               ) THEN
                DROP TABLE IF EXISTS {OAI_PROGRESS_MIGRATION_TABLE};
                CREATE TABLE {OAI_PROGRESS_MIGRATION_TABLE} (
                    worker TEXT PRIMARY KEY,
                    cursor_date DATE NOT NULL,
                    resumption_token TEXT NULL,
                    completed BOOLEAN NOT NULL DEFAULT FALSE,
                    last_attempt_at TIMESTAMPTZ NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                INSERT INTO {OAI_PROGRESS_MIGRATION_TABLE} (
                    worker,
                    cursor_date,
                    resumption_token,
                    completed,
                    last_attempt_at,
                    updated_at
                )
                WITH pending AS (
                    SELECT DISTINCT ON (dataset)
                        CASE dataset::text
                            WHEN 'pubmed' THEN 'pubmed_pmc_fm'
                            ELSE dataset::text
                        END AS worker,
                        harvest_date AS cursor_date,
                        NULLIF(resumption_token, '') AS resumption_token,
                        FALSE AS completed,
                        last_attempt_at,
                        updated_at
                    FROM {OAI_PROGRESS_TABLE}
                    WHERE completed = FALSE
                    ORDER BY dataset,
                        CASE
                            WHEN COALESCE(resumption_token, '') <> ''
                            THEN 0
                            ELSE 1
                        END,
                        harvest_date
                ),
                finished AS (
                    SELECT DISTINCT ON (old_oai.dataset)
                        CASE old_oai.dataset::text
                            WHEN 'pubmed' THEN 'pubmed_pmc_fm'
                            ELSE old_oai.dataset::text
                        END AS worker,
                        old_oai.harvest_date AS cursor_date,
                        NULL::text AS resumption_token,
                        TRUE AS completed,
                        old_oai.last_attempt_at,
                        old_oai.updated_at
                    FROM {OAI_PROGRESS_TABLE} AS old_oai
                    WHERE old_oai.completed = TRUE
                    AND NOT EXISTS (
                        SELECT 1
                        FROM pending
                        WHERE pending.worker = CASE old_oai.dataset::text
                            WHEN 'pubmed' THEN 'pubmed_pmc_fm'
                            ELSE old_oai.dataset::text
                        END
                    )
                    ORDER BY old_oai.dataset, old_oai.harvest_date DESC
                )
                SELECT
                    worker,
                    cursor_date,
                    resumption_token,
                    completed,
                    last_attempt_at,
                    updated_at
                FROM pending
                UNION ALL
                SELECT
                    worker,
                    cursor_date,
                    resumption_token,
                    completed,
                    last_attempt_at,
                    updated_at
                FROM finished;

                DROP TABLE {OAI_PROGRESS_TABLE};
                ALTER TABLE {OAI_PROGRESS_MIGRATION_TABLE}
                    RENAME TO sys_oai;
            END IF;
        END $$;
        """.strip(),
        f"""
        CREATE TABLE IF NOT EXISTS {OAI_PROGRESS_TABLE} (
            worker TEXT PRIMARY KEY,
            cursor_date DATE NOT NULL,
            resumption_token TEXT NULL,
            completed BOOLEAN NOT NULL DEFAULT FALSE,
            last_attempt_at TIMESTAMPTZ NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (
                resumption_token IS NULL
                OR btrim(resumption_token) <> ''
            )
        )
        """.strip(),
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'sys_oai__cursor_migration_pkey'
                AND conrelid = '{OAI_PROGRESS_TABLE}'::regclass
            ) THEN
                ALTER TABLE {OAI_PROGRESS_TABLE}
                    RENAME CONSTRAINT sys_oai__cursor_migration_pkey
                    TO sys_oai_pkey;
            END IF;
            IF EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'sys_oai__cursor_migration_worker_not_null'
                AND conrelid = '{OAI_PROGRESS_TABLE}'::regclass
            ) THEN
                ALTER TABLE {OAI_PROGRESS_TABLE}
                    RENAME CONSTRAINT sys_oai__cursor_migration_worker_not_null
                    TO sys_oai_worker_not_null;
            END IF;
            IF EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'sys_oai__cursor_migration_cursor_date_not_null'
                AND conrelid = '{OAI_PROGRESS_TABLE}'::regclass
            ) THEN
                ALTER TABLE {OAI_PROGRESS_TABLE}
                    RENAME CONSTRAINT
                        sys_oai__cursor_migration_cursor_date_not_null
                    TO sys_oai_cursor_date_not_null;
            END IF;
            IF EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'sys_oai__cursor_migration_completed_not_null'
                AND conrelid = '{OAI_PROGRESS_TABLE}'::regclass
            ) THEN
                ALTER TABLE {OAI_PROGRESS_TABLE}
                    RENAME CONSTRAINT
                        sys_oai__cursor_migration_completed_not_null
                    TO sys_oai_completed_not_null;
            END IF;
            IF EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'sys_oai__cursor_migration_updated_at_not_null'
                AND conrelid = '{OAI_PROGRESS_TABLE}'::regclass
            ) THEN
                ALTER TABLE {OAI_PROGRESS_TABLE}
                    RENAME CONSTRAINT
                        sys_oai__cursor_migration_updated_at_not_null
                    TO sys_oai_updated_at_not_null;
            END IF;
        END $$;
        """.strip(),
        f"""
        DROP INDEX IF EXISTS {table_name('sys_oai__dataset__idx')}
        """.strip(),
        f"""
        DROP INDEX IF EXISTS {table_name('sys_oai__harvest_date__idx')}
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_oai__completed__idx
        ON {OAI_PROGRESS_TABLE} (completed)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_oai__cursor_date__idx
        ON {OAI_PROGRESS_TABLE} (cursor_date)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_oai__last_attempt_at__idx
        ON {OAI_PROGRESS_TABLE} (last_attempt_at)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_oai__updated_at__idx
        ON {OAI_PROGRESS_TABLE} (updated_at)
        """.strip(),
    ]


async def ensure_oai_progress_storage(
    operations: Optional[List[dict]] = None,
) -> None:
    """Ensure shared OAI progress storage exists for hamster ingestion."""
    statements = _progress_storage_statements()
    if GlobalConfig.DRYRUN:
        if operations is not None:
            for sql in statements:
                operations.append({
                    'action': 'ensure_oai_progress_storage',
                    'sql': sql,
                })
        return

    for sql in statements:
        await execute(sql)


@dataclass
class HarvestTask:
    harvest_date: date
    resumption_token: Optional[str]
    completed: bool


class BaseOAIHarvester(ABC, Generic[RecordType]):
    """Shared functionality for OAI-PMH harvesting runs."""

    requires_oai_progress_storage = True

    def __init__(
        self,
        *,
        dataset_name: str,
        oai_endpoint: str,
        harvest_start_date: date,
        metadata_prefix: Optional[str],
        request_timeout: Tuple[int, int],
        sleep_seconds: int,
        logger: logging.Logger,
        debug_prefix: str,
        request_rate_limit_key: str = DEFAULT_REQUEST_RATE_LIMIT_KEY,
        request_min_interval_seconds: float = 0.0,
    ) -> None:
        self.dataset_name = dataset_name
        self.progress_table = OAI_PROGRESS_TABLE
        self.oai_endpoint = oai_endpoint
        self.harvest_start_date = harvest_start_date
        self.metadata_prefix = metadata_prefix
        self.request_timeout = request_timeout
        self.sleep_seconds = sleep_seconds
        self.logger = logger
        self.debug_prefix = debug_prefix
        self.request_rate_limiter = get_request_rate_limiter(
            request_rate_limit_key,
            request_min_interval_seconds,
        )

        self._prepared = False
        self.operations: Optional[List[dict]] = None
        self.dryrun_state = {
            'cursor_date': None,       # Optional[date]
            'resumption_token': None,  # Optional[str]
            'completed': False,
        }

    # --- abstract hooks -------------------------------------------------

    @abstractmethod
    def parse_oai_response(self, xml_text: str) -> Tuple[List[RecordType], Optional[str]]:
        """Parse the OAI-PMH response into domain records and next-token."""

    @abstractmethod
    async def persist_records(
        self,
        records: List[RecordType],
        operations: Optional[List[dict]] = None,
    ) -> Tuple[int, int]:
        """Persist harvested records and return (inserted, skipped)."""

    def serialize_record(self, record: RecordType) -> Any:
        """Return a JSON-serialisable representation for dry-run debug output."""
        return record

    async def enrich_records(
        self,
        records: List[RecordType],
        task: HarvestTask,
    ) -> List[RecordType]:
        """Optionally add source-specific supplemental metadata."""
        del task
        return records

    def log_task_complete(self, stats: dict) -> None:
        log_fn = self.logger.debug if GlobalConfig.DRYRUN else self.logger.info
        log_fn(
            'Harvest complete dataset=%s date=%s fetched=%s inserted=%s skipped=%s iterations=%s',
            self.dataset_name,
            stats.get('harvest_date'),
            stats.get('fetched'),
            stats.get('inserted'),
            stats.get('skipped'),
            stats.get('iterations'),
        )

    # --- public API -----------------------------------------------------

    async def run_forever(self) -> None:
        """Continuously process OAI tasks until interrupted."""
        while True:
            result = await self.run_cycle()
            if GlobalConfig.DRYRUN and not result:
                break

    async def run_cycle(self) -> Optional[dict]:
        """Process a single harvest cycle. Returns payload or None if idle."""
        stats, operations = await self.process_next_task()
        if stats is None and not operations:
            return None

        await asyncio.sleep(self.sleep_seconds)

        active = bool(operations)
        if stats:
            active = active or bool(stats.get('inserted') or stats.get('fetched') or stats.get('skipped'))

        payload = {
            'stats': stats,
            'operations': operations,
            'dataset': self.dataset_name,
            'active': active,
        }
        return payload

    async def process_next_task(self) -> Tuple[Optional[dict], List[dict]]:
        """Attempt to process the next available harvest task."""
        await self._prepare()
        task = await self.load_or_create_task()
        if task is None:
            log_fn = self.logger.debug if GlobalConfig.DRYRUN else self.logger.info
            log_fn(
                'No pending OAI harvest tasks for %s (up to %s).',
                self.dataset_name,
                self._yesterday(),
            )
            operations = self._handle_dryrun_ops('Dryrun: no operations to execute.')
            return None, operations

        stats = await self.process_task(task)
        self.log_task_complete(stats)
        operations = self._handle_dryrun_ops('Dryrun: cycle completed (no operations recorded).')
        return stats, operations

    # --- lifecycle helpers ---------------------------------------------

    async def _prepare(self) -> None:
        if self._prepared:
            return
        self.operations = [] if GlobalConfig.DRYRUN else None
        if GlobalConfig.DRYRUN:
            self.dryrun_state['cursor_date'] = None
            self.dryrun_state['resumption_token'] = None
            self.dryrun_state['completed'] = False
        self._prepared = True

    # --- persistence + bookkeeping -------------------------------------

    async def load_or_create_task(self) -> Optional[HarvestTask]:
        yesterday = self._yesterday()
        if GlobalConfig.DRYRUN:
            task = self._task_from_cursor(
                cursor_date=self.dryrun_state['cursor_date'],
                resumption_token=self.dryrun_state['resumption_token'],
                completed=bool(self.dryrun_state['completed']),
                cutoff_date=yesterday,
            )
            if task and self.operations is not None:
                action = (
                    'dryrun_resume_task'
                    if task.resumption_token
                    else 'dryrun_select_task'
                )
                self.operations.append({
                    'action': action,
                    'harvest_date': task.harvest_date.isoformat(),
                    'resumption_token': task.resumption_token,
                })
            return task

        rows = await query(
            f"""
            SELECT cursor_date, resumption_token, completed
            FROM {self.progress_table}
            WHERE worker = %s
            LIMIT 1
            """.strip(),
            (self.dataset_name,),
        )

        row = rows[0] if rows else {}
        return self._task_from_cursor(
            cursor_date=row.get('cursor_date'),
            resumption_token=row.get('resumption_token'),
            completed=bool(row.get('completed', False)),
            cutoff_date=yesterday,
        )

    def _task_from_cursor(
        self,
        *,
        cursor_date: Any,
        resumption_token: Optional[str],
        completed: bool,
        cutoff_date: date,
    ) -> Optional[HarvestTask]:
        if cursor_date is None:
            harvest_date = self.harvest_start_date
            token = None
            task_completed = False
        else:
            cursor_day = self._to_date(cursor_date)
            if completed:
                harvest_date = cursor_day + timedelta(days=1)
                token = None
                task_completed = False
            else:
                harvest_date = cursor_day
                token = (resumption_token or '').strip() or None
                task_completed = False

        if harvest_date > cutoff_date:
            return None
        return HarvestTask(harvest_date, token, task_completed)

    async def record_attempt(
        self,
        harvest_date: date,
        resumption_token: Optional[str],
    ) -> None:
        payload = {
            'action': 'record_attempt',
            'harvest_date': harvest_date.isoformat(),
            'resumption_token': resumption_token,
        }
        if GlobalConfig.DRYRUN:
            if self.operations is not None:
                self.operations.append(payload)
            self.dryrun_state['cursor_date'] = harvest_date
            self.dryrun_state['resumption_token'] = resumption_token
            self.dryrun_state['completed'] = False
            return
        await execute(
            f"""
            INSERT INTO {self.progress_table} (
                worker,
                cursor_date,
                resumption_token,
                completed,
                last_attempt_at,
                updated_at
            )
            VALUES (%s, %s, NULLIF(%s, ''), FALSE, CURRENT_TIMESTAMP,
                CURRENT_TIMESTAMP)
            ON CONFLICT (worker) DO UPDATE
            SET cursor_date = EXCLUDED.cursor_date,
                resumption_token = EXCLUDED.resumption_token,
                completed = FALSE,
                last_attempt_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            """.strip(),
            (self.dataset_name, harvest_date, resumption_token or ''),
        )

    async def save_resumption_token(self, harvest_date: date, token: str) -> None:
        payload = {
            'action': 'save_resumption_token',
            'harvest_date': harvest_date.isoformat(),
            'resumption_token': token,
        }
        if GlobalConfig.DRYRUN:
            if self.operations is not None:
                self.operations.append(payload)
            self.dryrun_state['cursor_date'] = harvest_date
            self.dryrun_state['resumption_token'] = token
            self.dryrun_state['completed'] = False
            return
        await execute(
            f"""
            INSERT INTO {self.progress_table} (
                worker,
                cursor_date,
                resumption_token,
                completed,
                last_attempt_at,
                updated_at
            )
            VALUES (%s, %s, %s, FALSE, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT (worker) DO UPDATE
            SET cursor_date = EXCLUDED.cursor_date,
                resumption_token = EXCLUDED.resumption_token,
                completed = FALSE,
                last_attempt_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            """.strip(),
            (self.dataset_name, harvest_date, token),
        )

    async def mark_completed(self, harvest_date: date) -> None:
        payload = {
            'action': 'mark_completed',
            'harvest_date': harvest_date.isoformat(),
        }
        if GlobalConfig.DRYRUN:
            if self.operations is not None:
                self.operations.append(payload)
            self.dryrun_state['cursor_date'] = harvest_date
            self.dryrun_state['resumption_token'] = None
            self.dryrun_state['completed'] = True
            return
        await execute(
            f"""
            INSERT INTO {self.progress_table} (
                worker,
                cursor_date,
                resumption_token,
                completed,
                last_attempt_at,
                updated_at
            )
            VALUES (%s, %s, NULL, TRUE, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT (worker) DO UPDATE
            SET cursor_date = EXCLUDED.cursor_date,
                resumption_token = NULL,
                completed = TRUE,
                last_attempt_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            """.strip(),
            (self.dataset_name, harvest_date),
        )

    # --- harvesting core ------------------------------------------------

    def build_oai_params(self, task: HarvestTask) -> dict:
        if task.resumption_token:
            return {
                'verb': 'ListRecords',
                'resumptionToken': task.resumption_token,
            }

        day = task.harvest_date.isoformat()
        params = {
            'verb': 'ListRecords',
            'from': day,
            'until': day,
        }
        if self.metadata_prefix:
            params['metadataPrefix'] = self.metadata_prefix
        return params

    async def fetch_oai_response(self, task: HarvestTask) -> str:
        params = self.build_oai_params(task)
        prepared = requests.Request('GET', self.oai_endpoint, params=params, headers=HEADERS).prepare()
        log_fn = self.logger.debug if GlobalConfig.DRYRUN else self.logger.info
        log_fn(
            'Fetching %s OAI records date=%s token=%s url=%s',
            self.dataset_name,
            task.harvest_date,
            task.resumption_token or '',
            prepared.url,
        )
        if GlobalConfig.DRYRUN:
            self.logger.info(
                '[Feed] %s fetching date=%s token=%s',
                self.debug_prefix,
                task.harvest_date,
                task.resumption_token or 'NONE',
            )
        if GlobalConfig.DEBUG:
            self.logger.debug('[%s] GET %s', self.debug_prefix, prepared.url)
        response = await self.request_rate_limiter.get(
            self.oai_endpoint,
            params=params,
            headers=HEADERS,
            timeout=self.request_timeout,
        )
        if response.status_code == 404 and 'noRecordsMatch' in response.text:
            return response.text
        response.raise_for_status()
        return response.text

    async def process_task(self, task: HarvestTask) -> dict:
        stats = {
            'dataset': self.dataset_name,
            'harvest_date': task.harvest_date.isoformat(),
            'fetched': 0,
            'inserted': 0,
            'skipped': 0,
            'iterations': 0,
        }
        current_token = task.resumption_token
        while True:
            if GlobalConfig.DRYRUN and stats['iterations'] >= 5:
                break
            await self.record_attempt(task.harvest_date, current_token)
            try:
                xml_text = await self.fetch_oai_response(
                    HarvestTask(task.harvest_date, current_token, task.completed),
                )
            except UpstreamBusyError:
                self.logger.debug(
                    'Deferred %s OAI request for %s due to upstream gate.',
                    self.dataset_name,
                    task.harvest_date,
                )
                break
            except requests.RequestException as exc:
                self.logger.error(
                    'Network error fetching %s OAI records for %s: %s',
                    self.dataset_name,
                    task.harvest_date,
                    exc,
                )
                break
            except Exception as exc:  # pragma: no cover - defensive guard
                self.logger.error(
                    'Unexpected error fetching %s OAI records for %s: %s',
                    self.dataset_name,
                    task.harvest_date,
                    exc,
                )
                break

            stats['iterations'] += 1
            records, next_token = self.parse_oai_response(xml_text)
            try:
                records = await self.enrich_records(
                    records,
                    HarvestTask(
                        task.harvest_date,
                        current_token,
                        task.completed,
                    ),
                )
            except UpstreamBusyError:
                self.logger.debug(
                    'Deferred %s enrichment for %s due to upstream gate.',
                    self.dataset_name,
                    task.harvest_date,
                )
                break
            stats['fetched'] += len(records)
            if GlobalConfig.DRYRUN and GlobalConfig.DEBUG and records:
                self._debug_records(records)
            # A page is the durable progress unit: write records first, then
            # advance the resumption token/completed marker.
            inserted, skipped = await self.persist_records(
                records, self.operations
            )
            if GlobalConfig.DRYRUN:
                self.logger.info(
                    '[Feed] %s parsed %s records; inserted=%s, skipped=%s',
                    self.debug_prefix,
                    len(records),
                    inserted,
                    skipped,
                )
            stats['inserted'] += inserted
            stats['skipped'] += skipped

            if next_token:
                await self.save_resumption_token(task.harvest_date, next_token)
                current_token = next_token
                if GlobalConfig.DRYRUN:
                    self.logger.info(
                        '[Feed] %s continuing with resumption token: %s',
                        self.debug_prefix,
                        next_token,
                    )
                continue

            await self.mark_completed(task.harvest_date)
            if GlobalConfig.DRYRUN:
                self.logger.info(
                    '[Feed] %s completed harvest date %s',
                    self.debug_prefix,
                    task.harvest_date,
                )
            break

        return stats

    # --- utilities ------------------------------------------------------

    def _debug_records(self, records: Sequence[RecordType]) -> None:
        for record in records:
            self.logger.info(
                '[Dryrun] Parsed record %s',
                json.dumps(self.serialize_record(record), ensure_ascii=False),
            )

    def _handle_dryrun_ops(self, empty_message: str) -> List[dict]:
        if not GlobalConfig.DRYRUN or self.operations is None:
            return []
        had_ops = bool(self.operations)
        operations = self._consume_operations()
        if not had_ops:
            return []
        return operations

    def _consume_operations(self) -> List[dict]:
        if not self.operations:
            return []
        ops = list(self.operations)
        self.operations.clear()
        return ops

    @staticmethod
    def _yesterday() -> date:
        return date.today() - timedelta(days=1)

    @staticmethod
    def _to_date(value: Any) -> date:
        if isinstance(value, date):
            return value
        if isinstance(value, datetime):
            return value.date()
        return datetime.fromisoformat(str(value)).date()


__all__ = [
    'BaseOAIHarvester',
    'HarvestTask',
    'OAI_PROGRESS_TABLE',
    'ensure_oai_progress_storage',
]
