import json
import logging
from typing import Any, Optional, Sequence


logger = logging.getLogger(__name__)

SUPPORTED_DATASETS = {'arxiv', 'pubmed'}


def select_datasets(name: Optional[str]) -> Sequence[str]:
    if not name:
        return sorted(SUPPORTED_DATASETS)
    normalized = name.strip().lower()
    if normalized in ('', 'feed', 'all', 'hamster'):
        return sorted(SUPPORTED_DATASETS)
    if normalized not in SUPPORTED_DATASETS:
        raise ValueError(
            'Hamster supports dataset filters: "arxiv" or "pubmed".'
        )
    return [normalized]


def sanitize_payload(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    if action in {'insert_ts_pubmed', 'insert'}:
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
    if action in {'insert_ts_arxiv', 'insert_arxiv'}:
        keep_keys = [
            'id',
            'submitter',
            'title',
            'authors',
            'abstract',
            'categories',
            'license',
            'version',
        ]
        return {key: payload.get(key) for key in keep_keys if key in payload}
    return payload


def summarize_operations(
    operations: Sequence[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    if not operations:
        return None

    detail_actions = {
        'insert_arxiv',
        'insert_ts_arxiv',
        'insert_ts_pubmed',
        'insert',
        'update_origin',
        'update_origin_preview',
        'simulate_update_origin',
        'simulate_update_origin_tar',
        'dryrun_probe',
        'update_origin_tar',
    }

    detail_entries: list[dict[str, Any]] = []
    counts: dict[str, int] = {}

    for op in operations:
        action = op.get('action')
        payload = {k: v for k, v in op.items() if k != 'action'}
        if action in detail_actions:
            entry: dict[str, Any] = {'action': action}
            if 'payload' in payload:
                entry['payload'] = sanitize_payload(action, payload['payload'])
            for key, value in payload.items():
                if key == 'payload':
                    continue
                entry[key] = value
            detail_entries.append(entry)
        else:
            counts[action] = counts.get(action, 0) + 1

    summary: dict[str, Any] = {}
    if detail_entries:
        summary['detail'] = detail_entries
    if counts:
        summary['counts'] = counts
    return summary or None


def log_cycle(worker: object, result: dict[str, Any]) -> None:
    summary = summarize_operations(result.get('operations') or [])
    worker_name = worker.__class__.__name__
    dataset = (
        result.get('dataset')
        or getattr(worker, 'dataset_name', None)
        or 'unknown'
    )
    stats = result.get('stats') or {}

    fetched = stats.get('fetched', stats.get('processed', 0))
    inserted = stats.get('inserted', stats.get('downloaded', 0))
    skipped = stats.get('skipped', stats.get('errors', 0))

    if stats:
        logger.info(
            f'[Hamster] {worker_name} finished cycle on {dataset!r}. '
            f'Fetched={fetched}, Inserted={inserted}, Skipped={skipped}.'
        )

    if not summary:
        return

    for entry in summary.get('detail', []):
        action = entry.get('action')
        payload = entry.get('payload', {})
        if action in {'insert_ts_pubmed', 'insert'}:
            logger.info(
                "[Hamster] {worker} will insert PubMed article {pmcid} "
                "titled '{title}' from '{journal}' published on {pub_date}"
                "{pmid_info}.".format(
                    worker=worker_name,
                    pmcid=payload.get('pmcid'),
                    title=payload.get('title'),
                    journal=payload.get('journal'),
                    pub_date=payload.get('pub_date'),
                    pmid_info=(
                        f" (PMID {payload.get('pmid')})"
                        if payload.get('pmid')
                        else ''
                    ),
                )
            )
        elif action in {'insert_ts_arxiv', 'insert_arxiv'}:
            logger.info(
                "[Hamster] {worker} will insert arXiv paper {paper_id} "
                "titled '{title}'.".format(
                    worker=worker_name,
                    paper_id=payload.get('id'),
                    title=payload.get('title'),
                )
            )
        elif action == 'update_origin_preview':
            detail = entry.get('detail', {})
            logger.info(
                '[Hamster] {worker} will upload PDF for paper {paper_id} '
                'to {target}.'.format(
                    worker=worker_name,
                    paper_id=entry.get('paper_id'),
                    target=detail.get('s3_key'),
                )
            )
        elif action == 'simulate_update_origin':
            detail = entry.get('detail', {})
            record_id = entry.get('id') or detail.get('id')
            sql = detail.get('sql') or (
                'UPDATE {table} SET origin_storage_id = {storage_id} '
                'WHERE id = {record_id};'
            ).format(
                table=detail.get('table'),
                storage_id=detail.get('planned_origin_storage_id'),
                record_id=record_id,
            )
            logger.info(
                '[Hamster] {worker} dry-run plan: {sql} Source={source}'.format(
                    worker=worker_name,
                    sql=sql,
                    source=detail.get('source'),
                )
            )
        elif action == 'update_origin':
            logger.info(
                '[Hamster] {worker} will update origin storage for paper '
                '{paper_id}.'.format(
                    worker=worker_name,
                    paper_id=entry.get('paper_id'),
                )
            )
        elif action == 'update_origin_tar':
            detail = entry.get('detail', {})
            logger.info(
                '[Hamster] {worker} will upload TAR package for PMCID '
                '{pmcid} to {target}.'.format(
                    worker=worker_name,
                    pmcid=detail.get('pmcid'),
                    target=detail.get('s3_key'),
                )
            )
        elif action == 'simulate_update_origin_tar':
            detail = entry.get('detail', {})
            sql = detail.get('sql') or (
                'UPDATE {table} SET original_tar_storage_id = {storage_id} '
                'WHERE article_id = {article_id} (PMCID {pmcid});'
            ).format(
                table=detail.get('table'),
                storage_id=detail.get('planned_original_tar_storage_id'),
                article_id=detail.get('article_id'),
                pmcid=detail.get('pmcid'),
            )
            logger.info(
                '[Hamster] {worker} dry-run plan: {sql}'.format(
                    worker=worker_name,
                    sql=sql,
                )
            )
        elif action == 'dryrun_probe':
            detail = entry.get('detail', {})
            probe_type = detail.get('type')
            if detail.get('warning') == 'no_records_available':
                logger.info(
                    '[Hamster] {worker} dry-run probe skipped: no records '
                    'available for dataset.'.format(worker=worker_name)
                )
                continue
            if probe_type == 'arxiv_pdf':
                logger.info(
                    '[Hamster] {worker} dry-run probe: testing ArXiv '
                    'download for paper {paper_id}.'.format(
                        worker=worker_name,
                        paper_id=detail.get('paper_id'),
                    )
                )
            elif probe_type == 'pubmed_tar':
                logger.info(
                    '[Hamster] {worker} dry-run probe: testing PubMed TAR '
                    'download for PMCID {pmcid}.'.format(
                        worker=worker_name,
                        pmcid=detail.get('pmcid'),
                    )
                )
            else:
                logger.info(
                    '[Hamster] {worker} dry-run probe: testing dataset item.'
                    .format(worker=worker_name)
                )

    for action, count in (summary.get('counts') or {}).items():
        logger.info(
            '[Hamster] {worker} identified {count} pending action(s) for '
            '{action!r}.'.format(
                worker=worker_name,
                count=count,
                action=action,
            )
        )


def emit_dryrun_payload(worker: object, result: dict[str, Any]) -> None:
    output = {
        'worker': worker.__class__.__name__,
        'dataset': (
            result.get('dataset')
            or getattr(worker, 'dataset_name', None)
        ),
    }
    stats = result.get('stats')
    if stats is not None:
        output['stats'] = stats
    summary = summarize_operations(result.get('operations') or [])
    if summary:
        output['operations'] = summary
    log_cycle(worker, result)
    logger.info('%s', json.dumps(output, ensure_ascii=False))
