import json
import logging
import time
import sys
import os
from typing import List, Optional, Sequence

# Ensure imports from root are possible
sys.path.append(os.getcwd())
# Ensure imports from services/api are possible (for auth, etc.)
sys.path.append(os.path.join(os.getcwd(), 'services/api'))


from lib.config import GlobalConfig
from lib.arxiv import (
    ArxivDerivedFieldsBackfillWorker,
    ArxivOAIHarvester,
    ArxivPDFFetcher,
)
from lib.medpub import MedpubOAIHarvester, PubMedTarFetcher
from workflows.preprocess.worker import PreprocessWorker, DATASETS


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
            'doi',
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
            'categories_flat',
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
        'simulate_update_origin',
        'simulate_update_origin_tar',
        'dryrun_probe',
        'update_origin_tar',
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
        elif action == 'simulate_update_origin':
            detail = entry.get('detail', {})
            record_id = entry.get('id') or detail.get('id')
            print(
                "[Feed] {worker} dry-run plan: {sql} Source={source}"
                .format(
                    worker=worker_name,
                    sql=detail.get('sql') or (
                        "UPDATE {table} SET origin_storage_id = {storage_id} WHERE id = {record_id};"
                        .format(
                            table=detail.get('table'),
                            storage_id=detail.get('planned_origin_storage_id'),
                            record_id=record_id,
                        )
                    ),
                    source=detail.get('source'),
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
        elif action == 'update_origin_tar':
            detail = entry.get('detail', {})
            print(
                "[Feed] {worker} will upload TAR package for PMCID {pmcid} to {target}."
                .format(
                    worker=worker_name,
                    pmcid=detail.get('pmcid'),
                    target=detail.get('s3_key'),
                )
            )
        elif action == 'simulate_update_origin_tar':
            detail = entry.get('detail', {})
            print(
                "[Feed] {worker} dry-run plan: {sql}"
                .format(
                    worker=worker_name,
                    sql=detail.get('sql') or (
                        "UPDATE {table} SET original_tar_storage_id = {storage_id} "
                        "WHERE article_id = {article_id} (PMCID {pmcid});"
                        .format(
                            table=detail.get('table'),
                            storage_id=detail.get('planned_original_tar_storage_id'),
                            article_id=detail.get('article_id'),
                            pmcid=detail.get('pmcid'),
                        )
                    ),
                )
            )
        elif action == 'dryrun_probe':
            detail = entry.get('detail', {})
            probe_type = detail.get('type')
            if detail.get('warning') == 'no_records_available':
                print(
                    "[Feed] {worker} dry-run probe skipped: no records available for dataset."
                    .format(worker=worker_name)
                )
                continue
            if probe_type == 'arxiv_pdf':
                print(
                    "[Feed] {worker} dry-run probe: testing ArXiv download for paper {paper_id}."
                    .format(worker=worker_name, paper_id=detail.get('paper_id'))
                )
            elif probe_type == 'pubmed_tar':
                print(
                    "[Feed] {worker} dry-run probe: testing PubMed TAR download for PMCID {pmcid}."
                    .format(worker=worker_name, pmcid=detail.get('pmcid'))
                )
            else:
                print(
                    "[Feed] {worker} dry-run probe: testing dataset item."
                    .format(worker=worker_name)
                )

    for action, count in (summary.get('counts') or {}).items():
        print(
            "[Feed] {worker} identified {count} pending action(s) for '{action}'."
            .format(worker=worker_name, count=count, action=action)
        )


def run(name: Optional[str], page_size: int = 0) -> None:  # page_size kept for CLI compatibility
    dataset_names = _select_datasets(name)
    workers: List = []

    # Preload configurations
    arxiv_config = next((cfg for cfg in DATASETS if cfg.name == 'arxiv'), None)
    pubmed_config = next((cfg for cfg in DATASETS if cfg.name == 'pubmed'), None)

    for dataset in dataset_names:
        if dataset == 'arxiv':
            workers.append(ArxivOAIHarvester())
            workers.append(ArxivDerivedFieldsBackfillWorker())
            # Add PreprocessWorker for Arxiv
            if arxiv_config:
                workers.append(PreprocessWorker(arxiv_config))
        elif dataset == 'medpub':
            workers.append(MedpubOAIHarvester())
            # Add PreprocessWorker for PubMed
            if pubmed_config:
                workers.append(PreprocessWorker(pubmed_config))

    if not workers:
        raise ValueError('Feed workflow requires at least one supported dataset.')

    logger.info('Starting feed workflow for datasets: %s', ', '.join(dataset_names))

    consecutive_idle = 0

    while True:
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

        sleep_seconds = 3  # Rest a full 3 seconds between cycles.

        if GlobalConfig.DRYRUN and not cycle_results:
            print("[Feed] No datasets emitted work this cycle.")

        time.sleep(sleep_seconds)


__all__ = [
    'run',
]
