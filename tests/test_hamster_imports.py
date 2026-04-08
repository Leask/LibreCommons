from hamster import run as hamster_run
from hamster import run_worker as hamster_run_worker
from hamster.postprocess import get_document_ready
from hamster.preprocess import PreprocessWorker


def test_hamster_public_entrypoints_are_aligned():
    assert hamster_run_worker is hamster_run


def test_preprocess_worker_comes_from_hamster():
    assert PreprocessWorker.__module__ == 'hamster.preprocess'


def test_postprocess_module_moved_to_hamster():
    assert get_document_ready.__module__ == 'hamster.postprocess'
