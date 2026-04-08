from .preprocess import DATASETS, DatasetConfig, PreprocessWorker


def run() -> None:
    from .main import run as _run

    _run()


run_worker = run

__all__ = [
    'DATASETS',
    'DatasetConfig',
    'PreprocessWorker',
    'run',
    'run_worker',
]
