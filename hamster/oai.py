from typing import Optional

from lib.arxiv import ArxivOAIHarvester
from lib.pubmed import MedpubOAIHarvester


SUPPORTED_DATASETS = {
    'arxiv': ArxivOAIHarvester,
    'medpub': MedpubOAIHarvester,
}


def run(dataset_name: Optional[str], limit: int = 0) -> None:
    del limit
    if not dataset_name:
        raise ValueError(
            'OAI workflow requires --dataset to be "arxiv" or "medpub".'
        )

    normalized = dataset_name.strip().lower()
    if normalized not in SUPPORTED_DATASETS:
        raise ValueError(
            'OAI workflow supports dataset filters: "arxiv" or "medpub".'
        )

    harvester_cls = SUPPORTED_DATASETS[normalized]
    harvester = harvester_cls()
    harvester.run_forever()


run_worker = run


__all__ = [
    'run',
    'run_worker',
]
