import json
import logging
from typing import Any, Optional, Sequence


logger = logging.getLogger(__name__)

SUPPORTED_DATASETS = {
    'arxiv',
    'github-preprocess',
    'github-sync',
    'pubmed',
}
DEFAULT_DATASETS = {
    'arxiv',
    'github-preprocess',
    'github-sync',
    'pubmed',
}


def select_datasets(name: Optional[str]) -> Sequence[str]:
    if not name:
        return sorted(DEFAULT_DATASETS)
    normalized = name.strip().lower()
    if normalized in ('', 'feed', 'all', 'hamster'):
        return sorted(DEFAULT_DATASETS)
    if normalized not in SUPPORTED_DATASETS:
        raise ValueError(
            'Hamster supports dataset filters: "arxiv", "pubmed", '
            '"github-sync", or "github-preprocess".'
        )
    return [normalized]


def sanitize_payload(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    if action in {
        'insert_ts_pubmed',
        'insert',
        'upsert_pubmed_oai_metadata',
    }:
        keep_keys = [
            'pmcid',
            'pmid',
            'publisher_id_raw',
            'article_type_raw',
            'title',
            'journal',
            'publish_date',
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
    if action in {
        'insert_ts_arxiv',
        'insert_arxiv',
        'upsert_arxiv_oai_metadata',
    }:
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
        'upsert_pubmed_oai_metadata',
        'upsert_arxiv_oai_metadata',
        'dryrun_probe',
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
    updated = stats.get('updated', 0)
    skipped = stats.get('skipped', stats.get('errors', 0))

    if stats:
        logger.info(
            f'[Hamster] {worker_name} finished cycle on {dataset!r}. '
            f'Fetched={fetched}, Inserted={inserted}, Updated={updated}, '
            f'Skipped={skipped}.'
        )

    if not summary:
        return

    for entry in summary.get('detail', []):
        action = entry.get('action')
        payload = entry.get('payload', {})
        if action in {
            'insert_ts_pubmed',
            'insert',
            'upsert_pubmed_oai_metadata',
        }:
            logger.info(
                "[Hamster] {worker} will upsert PubMed article {pmcid} "
                "titled '{title}' from '{journal}' published on "
                "{publish_date}"
                "{pmid_info}.".format(
                    worker=worker_name,
                    pmcid=payload.get('pmcid'),
                    title=payload.get('title'),
                    journal=payload.get('journal'),
                    publish_date=payload.get('publish_date'),
                    pmid_info=(
                        f" (PMID {payload.get('pmid')})"
                        if payload.get('pmid')
                        else ''
                    ),
                )
            )
        elif action in {
            'insert_ts_arxiv',
            'insert_arxiv',
            'upsert_arxiv_oai_metadata',
        }:
            logger.info(
                "[Hamster] {worker} will upsert arXiv paper {paper_id} "
                "titled '{title}'.".format(
                    worker=worker_name,
                    paper_id=payload.get('id'),
                    title=payload.get('title'),
                )
            )
        elif action == 'dryrun_probe':
            detail = entry.get('detail', {})
            if detail.get('warning') == 'no_records_available':
                logger.info(
                    '[Hamster] {worker} dry-run probe skipped: no records '
                    'available for dataset.'.format(worker=worker_name)
                )
                continue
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
