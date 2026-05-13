from __future__ import annotations

import json
import logging
import asyncio
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Generic, List, Optional, Sequence, Tuple, TypeVar
from uuid import uuid4

import requests

from lib.env import GlobalConfig
from lib.db import execute, query
from lib.db import table_name
from lib.sql import (
    build_load_oai_task_sql,
    build_mark_oai_completed_sql,
    build_oai_progress_storage_statements,
    build_record_oai_attempt_sql,
    build_save_oai_resumption_token_sql,
)
from lib.upstream import (
    BACKGROUND_PRIORITY,
    UpstreamBusyError,
    UpstreamGateSpec,
    delay_upstream_start_slot,
    run_upstream_operation,
)
from lib.utilitas import HEADERS
from lib.worker_claims import (
    DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    release_worker_claim_safely,
    try_claim_worker_task,
)


RecordType = TypeVar('RecordType')
OAI_PROGRESS_TABLE = table_name('sys_oai')
DEFAULT_REQUEST_RATE_LIMIT_KEY = 'oai'


def _token_label(token: Optional[str]) -> str:
    if not token:
        return 'FIRST'
    token = str(token)
    if len(token) <= 18:
        return token
    return f'{token[:8]}...{token[-8:]}'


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
    return build_oai_progress_storage_statements(
        table_name=OAI_PROGRESS_TABLE,
    )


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
        too_many_requests_backoff_seconds: float = 60.0,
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
        self.too_many_requests_backoff_seconds = (
            too_many_requests_backoff_seconds
        )
        self.worker_id = str(uuid4())
        self.claim_key = f'oai:{self.dataset_name}'
        self.claim_type = f'oai:{self.dataset_name}'
        self.claim_lease_seconds = DEFAULT_WORKER_CLAIM_LEASE_SECONDS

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
    ) -> Tuple[int, int, int]:
        """Persist harvested records and return inserted, updated, skipped."""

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
            'Harvest complete dataset=%s date=%s fetched=%s inserted=%s '
            'updated=%s skipped=%s iterations=%s',
            self.dataset_name,
            stats.get('harvest_date'),
            stats.get('fetched'),
            stats.get('inserted'),
            stats.get('updated'),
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

        if not GlobalConfig.DRYRUN:
            claimed = await try_claim_worker_task(
                task_key=self.claim_key,
                task_type=self.claim_type,
                worker_id=self.worker_id,
                lease_seconds=self.claim_lease_seconds,
            )
            if not claimed:
                return None, []

        try:
            stats = await self.process_task(task)
            self.log_task_complete(stats)
            operations = self._handle_dryrun_ops(
                'Dryrun: cycle completed (no operations recorded).'
            )
            return stats, operations
        finally:
            if not GlobalConfig.DRYRUN:
                await release_worker_claim_safely(
                    task_key=self.claim_key,
                    worker_id=self.worker_id,
                )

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
            build_load_oai_task_sql(
                table_name=self.progress_table,
            ),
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
            build_record_oai_attempt_sql(
                table_name=self.progress_table,
            ),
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
            build_save_oai_resumption_token_sql(
                table_name=self.progress_table,
            ),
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
            build_mark_oai_completed_sql(
                table_name=self.progress_table,
            ),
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
            'Preparing %s OAI request date=%s token=%s url=%s',
            self.dataset_name,
            task.harvest_date,
            _token_label(task.resumption_token),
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
        started_at = time.perf_counter()
        response = await self.request_rate_limiter.get(
            self.oai_endpoint,
            params=params,
            headers=HEADERS,
            timeout=self.request_timeout,
        )
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        response_headers = getattr(response, 'headers', {}) or {}
        self.logger.info(
            'OAI HTTP completed dataset=%s gate_key=%s date=%s token=%s '
            'status=%s elapsed_ms=%s retry_after=%s x_rate_limit_limit=%s '
            'x_rate_limit_remaining=%s x_rate_limit_reset=%s url=%s',
            self.dataset_name,
            self.request_rate_limiter.key,
            task.harvest_date,
            _token_label(task.resumption_token),
            response.status_code,
            elapsed_ms,
            response_headers.get('Retry-After'),
            response_headers.get('X-RateLimit-Limit'),
            response_headers.get('X-RateLimit-Remaining'),
            response_headers.get('X-RateLimit-Reset'),
            prepared.url,
        )
        if response.status_code == 404 and 'noRecordsMatch' in response.text:
            return response.text
        if response.status_code == 429:
            await delay_upstream_start_slot(
                self.request_rate_limiter.key,
                self.too_many_requests_backoff_seconds,
                message=(
                    f'{self.dataset_name} OAI returned 429 for '
                    f'{prepared.url}'
                ),
            )
        response.raise_for_status()
        return response.text

    async def process_task(self, task: HarvestTask) -> dict:
        stats = {
            'dataset': self.dataset_name,
            'harvest_date': task.harvest_date.isoformat(),
            'fetched': 0,
            'inserted': 0,
            'updated': 0,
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
                self.logger.info(
                    'Deferred %s OAI request for %s token=%s due to '
                    'upstream gate key=%s.',
                    self.dataset_name,
                    task.harvest_date,
                    _token_label(current_token),
                    self.request_rate_limiter.key,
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
            inserted, updated, skipped = await self.persist_records(
                records, self.operations
            )
            if GlobalConfig.DRYRUN:
                self.logger.info(
                    '[Feed] %s parsed %s records; inserted=%s, '
                    'updated=%s, skipped=%s',
                    self.debug_prefix,
                    len(records),
                    inserted,
                    updated,
                    skipped,
                )
            stats['inserted'] += inserted
            stats['updated'] += updated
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
