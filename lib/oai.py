from __future__ import annotations

import json
import logging
import asyncio
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Generic, List, Optional, Sequence, Tuple, TypeVar

import requests

from lib.env import GlobalConfig
from lib.db import execute, query
from lib.utilitas import HEADERS


RecordType = TypeVar('RecordType')
OAI_PROGRESS_TABLE = 'oai_progress'


def _progress_storage_statements() -> List[str]:
    return [
        f"""
        CREATE TABLE IF NOT EXISTS {OAI_PROGRESS_TABLE} (
            dataset VARCHAR NOT NULL,
            harvest_date DATE NOT NULL,
            resumption_token TEXT NOT NULL DEFAULT '',
            completed BOOLEAN NOT NULL DEFAULT FALSE,
            last_attempt_at TIMESTAMP WITHOUT TIME ZONE NULL,
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (dataset, harvest_date)
        )
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS idx_{OAI_PROGRESS_TABLE}_dataset
        ON {OAI_PROGRESS_TABLE} (dataset)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS idx_{OAI_PROGRESS_TABLE}_harvest_date
        ON {OAI_PROGRESS_TABLE} (harvest_date)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS idx_{OAI_PROGRESS_TABLE}_completed
        ON {OAI_PROGRESS_TABLE} (completed)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS idx_{OAI_PROGRESS_TABLE}_resumption_token
        ON {OAI_PROGRESS_TABLE} (resumption_token)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS idx_{OAI_PROGRESS_TABLE}_last_attempt_at
        ON {OAI_PROGRESS_TABLE} (last_attempt_at)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS idx_{OAI_PROGRESS_TABLE}_updated_at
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
    resumption_token: str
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

        self._prepared = False
        self.operations: Optional[List[dict]] = None
        self.dryrun_state = {
            'completed': set(),  # set[date]
            'tokens': {},        # dict[date, str]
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

    async def run_cycle(self, *, sleep: bool = True) -> Optional[dict]:
        """Process a single harvest cycle. Returns payload or None if idle."""
        stats, operations = await self.process_next_task()
        if stats is None and not operations:
            return None

        if sleep:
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
            self.dryrun_state['completed'].clear()
            self.dryrun_state['tokens'].clear()
        self._prepared = True

    # --- persistence + bookkeeping -------------------------------------

    async def load_or_create_task(self) -> Optional[HarvestTask]:
        yesterday = self._yesterday()
        if GlobalConfig.DRYRUN:
            pending_with_tokens = sorted(
                [
                    (day, token)
                    for day, token in self.dryrun_state['tokens'].items()
                    if token and day <= yesterday and day not in self.dryrun_state['completed']
                ],
                key=lambda item: item[0],
            )
            if pending_with_tokens:
                day, token = pending_with_tokens[0]
                if self.operations is not None:
                    self.operations.append({
                        'action': 'dryrun_resume_task',
                        'harvest_date': day.isoformat(),
                        'resumption_token': token,
                    })
                return HarvestTask(day, token, False)

            candidate = self.harvest_start_date
            while candidate <= yesterday:
                if candidate not in self.dryrun_state['completed']:
                    if self.operations is not None:
                        self.operations.append({
                            'action': 'dryrun_select_task',
                            'harvest_date': candidate.isoformat(),
                        })
                    token = self.dryrun_state['tokens'].get(candidate, '')
                    return HarvestTask(candidate, token, False)
                candidate += timedelta(days=1)
            return None

        rows = await query(
            f"""
            SELECT harvest_date, resumption_token, completed
            FROM {self.progress_table}
            WHERE dataset = %s AND harvest_date <= %s AND completed = FALSE
            ORDER BY CASE WHEN resumption_token != '' THEN 0 ELSE 1 END,
                     COALESCE(last_attempt_at, to_timestamp(0)),
                     harvest_date
            LIMIT 1
            """.strip(),
            (self.dataset_name, yesterday),
        )

        if rows:
            row = rows[0]
            return HarvestTask(
                harvest_date=self._to_date(row['harvest_date']),
                resumption_token=row.get('resumption_token', '') or '',
                completed=row.get('completed', False),
            )

        existing = await query(
            f"SELECT harvest_date FROM {self.progress_table} WHERE dataset = %s",
            (self.dataset_name,),
        )
        known_dates = {self._to_date(r['harvest_date']) for r in existing}
        candidate = self.harvest_start_date
        while candidate <= yesterday:
            if candidate not in known_dates:
                if GlobalConfig.DRYRUN:
                    if self.operations is not None:
                        self.operations.append({
                            'action': 'seed_task',
                            'harvest_date': candidate.isoformat(),
                        })
                    return HarvestTask(candidate, '', False)
                await execute(
                    f"""
                    INSERT INTO {self.progress_table} (dataset, harvest_date)
                    VALUES (%s, %s)
                    ON CONFLICT (dataset, harvest_date) DO NOTHING
                    """.strip(),
                    (self.dataset_name, candidate),
                )
                return HarvestTask(candidate, '', False)
            candidate += timedelta(days=1)
        return None

    async def record_attempt(self, harvest_date: date) -> None:
        payload = {
            'action': 'record_attempt',
            'harvest_date': harvest_date.isoformat(),
        }
        if GlobalConfig.DRYRUN:
            if self.operations is not None:
                self.operations.append(payload)
            return
        await execute(
            f"""
            UPDATE {self.progress_table}
            SET last_attempt_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE dataset = %s AND harvest_date = %s
            """.strip(),
            (self.dataset_name, harvest_date),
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
            self.dryrun_state['tokens'][harvest_date] = token
            return
        await execute(
            f"""
            UPDATE {self.progress_table}
            SET resumption_token = %s,
                last_attempt_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE dataset = %s AND harvest_date = %s
            """.strip(),
            (token, self.dataset_name, harvest_date),
        )

    async def mark_completed(self, harvest_date: date) -> None:
        payload = {
            'action': 'mark_completed',
            'harvest_date': harvest_date.isoformat(),
        }
        if GlobalConfig.DRYRUN:
            if self.operations is not None:
                self.operations.append(payload)
            self.dryrun_state['completed'].add(harvest_date)
            self.dryrun_state['tokens'][harvest_date] = ''
            return
        await execute(
            f"""
            UPDATE {self.progress_table}
            SET resumption_token = '',
                completed = TRUE,
                last_attempt_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE dataset = %s AND harvest_date = %s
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
        response = await asyncio.to_thread(
            requests.get,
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
        current_token = task.resumption_token or ''
        while True:
            if GlobalConfig.DRYRUN and stats['iterations'] >= 5:
                break
            await self.record_attempt(task.harvest_date)
            try:
                xml_text = await self.fetch_oai_response(
                    HarvestTask(task.harvest_date, current_token, task.completed),
                )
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
            records = await self.enrich_records(
                records,
                HarvestTask(task.harvest_date, current_token, task.completed),
            )
            stats['fetched'] += len(records)
            if GlobalConfig.DRYRUN and GlobalConfig.DEBUG and records:
                self._debug_records(records)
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
                    await asyncio.sleep(0.1)
                else:
                    await asyncio.sleep(1)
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
