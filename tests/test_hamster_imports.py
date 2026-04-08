from services.hamster import run as hamster_run
from services.hamster import run_worker as hamster_run_worker
from services.hamster.postprocess import get_document_ready
from services.hamster.preprocess import PreprocessWorker


def test_hamster_public_entrypoints_are_aligned():
    assert hamster_run_worker is hamster_run


def test_preprocess_worker_comes_from_hamster():
    assert PreprocessWorker.__module__ == 'services.hamster.preprocess'


def test_postprocess_module_moved_to_hamster():
    assert get_document_ready.__module__ == 'services.hamster.postprocess'
