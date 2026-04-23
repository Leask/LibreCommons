import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from lib.db import query, table_name
from lib.sql import build_update_pubmed_impact_metrics_sql


logger = logging.getLogger(__name__)

PUBMED_ARTICLE_TABLE = table_name('data_pubmed')
PUBMED_CITATION_TABLE = table_name('data_pubmed_citation')


class PubMedImpactMaintenanceWorker:
    sleep_seconds = 1

    def __init__(
        self,
        *,
        query_fn: Callable[..., Awaitable[list[dict]]] = query,
    ) -> None:
        self.query_fn = query_fn
        self.dataset_name = 'pubmed_impact_maintenance'

    async def run_cycle(self) -> Optional[Dict[str, Any]]:
        sql = build_update_pubmed_impact_metrics_sql(
            article_table_name=PUBMED_ARTICLE_TABLE,
            citation_table_name=PUBMED_CITATION_TABLE,
        )
        try:
            rows = await self.query_fn(sql, access_mode='primary')
        except Exception as exc:
            logger.error(
                'PubMed impact maintenance worker failed: %s',
                exc,
                exc_info=True,
            )
            return {
                'dataset': self.dataset_name,
                'stats': {
                    'checked': 0,
                    'updated_articles': 0,
                    'reference_count_changed': 0,
                    'citation_count_changed': 0,
                    'citation_score_changed': 0,
                    'impact_score_changed': 0,
                    'errors': 1,
                },
                'operations': [],
                'active': True,
            }

        if not rows:
            return {
                'dataset': self.dataset_name,
                'stats': {
                    'checked': 0,
                    'updated_articles': 0,
                    'reference_count_changed': 0,
                    'citation_count_changed': 0,
                    'citation_score_changed': 0,
                    'impact_score_changed': 0,
                    'errors': 0,
                },
                'operations': [],
                'active': False,
            }

        row = rows[0]
        pmcid = row.get('pmcid')
        reference_changed = bool(row.get('reference_count_changed'))
        citation_changed = bool(row.get('citation_count_changed'))
        citation_score_changed = bool(row.get('citation_score_changed'))
        impact_score_changed = bool(row.get('impact_score_changed'))
        logger.info(
            'PubMed impact maintenance: pmcid=%s reference_count=%s->%s '
            'citation_count=%s->%s citation_score=%s->%s '
            'impact_score=%s->%s',
            pmcid,
            row.get('previous_reference_count'),
            row.get('stored_reference_count'),
            row.get('previous_citation_count'),
            row.get('stored_citation_count'),
            row.get('previous_citation_score'),
            row.get('stored_citation_score'),
            row.get('previous_impact_score'),
            row.get('stored_impact_score'),
        )

        return {
            'dataset': self.dataset_name,
            'stats': {
                'checked': 1,
                'updated_articles': 1,
                'reference_count_changed': int(reference_changed),
                'citation_count_changed': int(citation_changed),
                'citation_score_changed': int(citation_score_changed),
                'impact_score_changed': int(impact_score_changed),
                'errors': 0,
            },
            'operations': [{
                'pmcid': pmcid,
                'computed_reference_count': row.get(
                    'computed_reference_count',
                ),
                'computed_citation_count': row.get(
                    'computed_citation_count',
                ),
                'stored_reference_count': row.get('stored_reference_count'),
                'stored_citation_count': row.get('stored_citation_count'),
                'computed_citation_score': row.get(
                    'computed_citation_score',
                ),
                'computed_impact_score': row.get('computed_impact_score'),
                'stored_citation_score': row.get('stored_citation_score'),
                'stored_impact_score': row.get('stored_impact_score'),
            }],
            'active': True,
        }


PubMedCitationCountWorker = PubMedImpactMaintenanceWorker


__all__ = [
    'PUBMED_ARTICLE_TABLE',
    'PUBMED_CITATION_TABLE',
    'PubMedCitationCountWorker',
    'PubMedImpactMaintenanceWorker',
]
