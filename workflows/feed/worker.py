import json
import logging
import time
from typing import List, Optional, Sequence

from lib.config import GlobalConfig
from lib.arxiv import ArxivOAIHarvester, ArxivPDFFetcher
from lib.medpub import MedpubOAIHarvester


logger = logging.getLogger(__name__)

SUPPORTED_DATASETS = {'arxiv', 'medpub'}


def _select_datasets(name: Optional[str]) -> Sequence[str]:
    if not name:
        return sorted(SUPPORTED_DATASETS)
    normalized = name.strip().lower()
    if normalized in ('', 'feed', 'all'):
        return sorted(SUPPORTED_DATASETS)
    if normalized not in SUPPORTED_DATASETS:
        raise ValueError('Feed workflow supports dataset filters: "arxiv" or "medpub".')
    return [normalized]


def _sanitize_payload(action: str, payload: dict) -> dict:
    if action == 'insert_ts_medpub':
        keep_keys = [
            'pmcid',
            'pmid',
            'publisher_id_raw',
            'article_type_raw',
            'title',
            'journal',
            'pub_date',
            'pub_date_year',
            'language',
            'country',
            'publication_types',
            'keywords',
            'history',
            'funding',
            'permissions',
            'supplementary_materials',
            'article_ids_flat',
            'processing_meta',
        ]
        return {key: payload.get(key) for key in keep_keys if key in payload}
    if action == 'insert_ts_arxiv':
        keep_keys = [
            'paper_id',
            'title',
            'authors',
            'abstract',
            'categories',
            'license',
            'url',
            'versions',
        ]
        return {key: payload.get(key) for key in keep_keys if key in payload}
    return payload


def _summarize_operations(operations: List[dict]) -> Optional[dict]:
    if not operations:
        return None

    detail_actions = {
        'insert_ts_arxiv',
        'insert_ts_medpub',
        'update_origin',
        'update_origin_preview',
    }

    detail_entries: List[dict] = []
    counts: dict = {}

    for op in operations:
        action = op.get('action')
        payload = {k: v for k, v in op.items() if k != 'action'}
        if action in detail_actions:
            entry = {'action': action}
            if 'payload' in payload:
                entry['payload'] = _sanitize_payload(action, payload['payload'])
            for key, value in payload.items():
                if key in {'payload'}:
                    continue
                entry[key] = value
            detail_entries.append(entry)
        else:
            counts[action] = counts.get(action, 0) + 1

    summary: dict = {}
    if detail_entries:
        summary['detail'] = detail_entries
    if counts:
        summary['counts'] = counts
    return summary or None


def _log_cycle(worker, result: dict, summary: Optional[dict]) -> None:
    worker_name = worker.__class__.__name__
    dataset = result.get('dataset') or getattr(worker, 'dataset_name', None) or 'unknown'
    stats = result.get('stats') or {}

    fetched = stats.get('fetched', stats.get('processed', 0))
    inserted = stats.get('inserted', stats.get('downloaded', 0))
    skipped = stats.get('skipped', stats.get('errors', 0))

    if stats:
        print(
            f"[Feed] {worker_name} finished cycle on '{dataset}'. "
            f"Fetched={fetched}, Inserted={inserted}, Skipped={skipped}."
        )

    if not summary:
        return

    for entry in summary.get('detail', []):
        action = entry.get('action')
        payload = entry.get('payload', {})
        if action == 'insert_ts_medpub':
            print(
                "[Feed] {worker} will insert MedPub article {pmcid} titled '{title}' "
                "from '{journal}' published on {pub_date}{pmid_info}."
                .format(
                    worker=worker_name,
                    pmcid=payload.get('pmcid'),
                    title=payload.get('title'),
                    journal=payload.get('journal'),
                    pub_date=payload.get('pub_date'),
                    pmid_info=f" (PMID {payload.get('pmid')})" if payload.get('pmid') else ''
                )
            )
        elif action == 'insert_ts_arxiv':
            print(
                "[Feed] {worker} will insert arXiv paper {paper_id} titled '{title}'."
                .format(
                    worker=worker_name,
                    paper_id=payload.get('paper_id'),
                    title=payload.get('title'),
                )
            )
        elif action == 'update_origin_preview':
            detail = entry.get('detail', {})
            print(
                "[Feed] {worker} will upload PDF for paper {paper_id} to {target}."
                .format(
                    worker=worker_name,
                    paper_id=entry.get('paper_id'),
                    target=detail.get('s3_key'),
                )
            )
        elif action == 'update_origin':
            print(
                "[Feed] {worker} will update origin storage for paper {paper_id}."
                .format(
                    worker=worker_name,
                    paper_id=entry.get('paper_id'),
                )
            )

    for action, count in (summary.get('counts') or {}).items():
        print(
            "[Feed] {worker} identified {count} pending action(s) for '{action}'."
            .format(worker=worker_name, count=count, action=action)
        )


def run(name: Optional[str], page_size: int = 0) -> None:  # page_size kept for CLI compatibility
    dataset_names = _select_datasets(name)
    workers: List = []
    for dataset in dataset_names:
        if dataset == 'arxiv':
            workers.append(ArxivOAIHarvester())
            workers.append(ArxivPDFFetcher())
        elif dataset == 'medpub':
            workers.append(MedpubOAIHarvester())

    if not workers:
        raise ValueError('Feed workflow requires at least one supported dataset.')

    logger.info('Starting feed workflow for datasets: %s', ', '.join(dataset_names))

    consecutive_idle = 0

    while True:
        cycle_start = time.time()
        cycle_results = []

        for worker in workers:
            result = worker.run_cycle(sleep=False)
            if result:
                cycle_results.append((worker, result))

        if GlobalConfig.DRYRUN:
            for worker, result in cycle_results:
                output = {
                    'worker': worker.__class__.__name__,
                    'dataset': result.get('dataset') or getattr(worker, 'dataset_name', None),
                }
                stats = result.get('stats')
                if stats is not None:
                    output['stats'] = stats
                operations = result.get('operations') or []
                summary = _summarize_operations(operations)
                if summary:
                    output['operations'] = summary
                _log_cycle(worker, result, summary)
                print(json.dumps(output, ensure_ascii=False))
        else:
            for worker, result in cycle_results:
                logger.info('Worker %s produced stats=%s operations=%s',
                            worker.__class__.__name__,
                            result.get('stats'),
                            len(result.get('operations') or []))

        has_work = any(result.get('active') for _, result in cycle_results)
        consecutive_idle = 0 if has_work else consecutive_idle + 1

        elapsed = time.time() - cycle_start
        sleep_seconds = max(0, 30 - elapsed)

        if GlobalConfig.DRYRUN:
            if not cycle_results:
                print("[Feed] No datasets emitted work this cycle.")
            if sleep_seconds > 0:
                time.sleep(min(5, sleep_seconds))
            continue

        if sleep_seconds > 0:
            time.sleep(sleep_seconds)


__all__ = [
    'run',
]
