from dataset import get_dataset
from lib.hatchet import push_dataset_event
from lib.meta import parse_jsonl, parse_parquet
import os

DATASET_BASE = '/Volumes/Ann/Datasets/meta'
DATASETS = {
    'cc12m': {'meta_path': 'meta.tsv'},
    'cc12m_cleaned': {'meta_path': 'meta.jsonl'},
    'cc12m_woman': {'meta_path': 'meta.jsonl'},  # done
    'vintage_450k': {'meta_path': 'meta.parquet'},  # done
    'PD12M': {'meta_path': 'meta'},  # done
    'wiki_ft': {'meta_path': 'meta'},
}

DATASET = 'cc12m_cleaned'
META_PATH = os.path.join(DATASET_BASE, DATASET, DATASETS[DATASET]['meta_path'])
BATCH_SIZE = 1

buffer = []
ds = get_dataset(DATASET)
# last_item = 0
limit = 0


def stop():
    import sys
    sys.exit(0)


def trigger(force=False):
    global buffer
    if force or len(buffer) >= BATCH_SIZE:
        push_dataset_event('fetch', DATASET, buffer)
        buffer = []


def run_host():
    global buffer
    i = 0
    meta_files = []
    if os.path.isdir(META_PATH):
        for meta_file in sorted(os.listdir(META_PATH)):
            meta_files.append(os.path.join(META_PATH, meta_file))
    else:
        meta_files.append(META_PATH)
    for meta_file in meta_files:
        if meta_file.endswith('.parquet'):
            meta_items = parse_parquet(meta_file).iterrows()
        elif meta_file.endswith('.jsonl'):
            meta_items = parse_jsonl(meta_file)
        elif meta_file.endswith('.DS_Store'):
            continue
        else:
            raise ValueError(f'Unsupported file format: {meta_file}')
        for meta in meta_items:
            i += 1
            meta = ds.map_meta(meta)
            meta_snapshot = ds.snapshot(meta)
            if ds.exists(meta):
                print(f"Skipping existing: {meta_snapshot}")
                continue
            print(f"Processing row {i}: {meta_snapshot}")
            # print(meta)
            buffer.append(meta)
            trigger()
            if limit > 0 and i >= limit:
                break
    trigger(force=True)
    print('Done!')


__all__ = [
    'run_host'
]
