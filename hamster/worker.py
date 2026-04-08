from . import main as _main
from .main import (  # noqa: F401
    ArxivOAIHarvester,
    DATASETS,
    MedpubOAIHarvester,
    PreprocessWorker,
    build_pipeline,
    build_default_preprocessors,
    build_workers,
    run,
    run_worker,
)


def build_workers(name):
    _main.ArxivOAIHarvester = ArxivOAIHarvester
    _main.MedpubOAIHarvester = MedpubOAIHarvester
    _main.build_default_preprocessors = build_default_preprocessors
    return _main.build_pipeline(name)


__all__ = [
    'ArxivOAIHarvester',
    'DATASETS',
    'MedpubOAIHarvester',
    'PreprocessWorker',
    'build_default_preprocessors',
    'build_pipeline',
    'build_workers',
    'run',
    'run_worker',
]
