from hamster.cache import MarkdownCacheWorker
from hamster.cleanup import CleanupWorker
from hamster.service import build_pipeline, run as hamster_run
from hamster.pubmed_citations import PubMedImpactMaintenanceWorker


def test_hamster_public_entrypoint_comes_from_service():
    assert hamster_run.__module__ == 'hamster.service'


def test_hamster_pipeline_builder_stays_in_service():
    assert build_pipeline.__module__ == 'hamster.service'


def test_markdown_cache_worker_comes_from_hamster():
    assert MarkdownCacheWorker.__module__ == 'hamster.cache'


def test_cleanup_worker_comes_from_hamster():
    assert CleanupWorker.__module__ == 'hamster.cleanup'


def test_pubmed_impact_worker_comes_from_hamster():
    assert (
        PubMedImpactMaintenanceWorker.__module__
        == 'hamster.pubmed_citations'
    )
