from dataset import get_dataset
from lib.hatchet import hatchet
from lib.meta import parse_parquet
import os

DATASET = 'vintage_450k'
META_PATH = '/Volumes/Ann/Datasets/meta/vintage_450k/meta.parquet'

BATCH_SIZE = 1

last_item = 0
buffer = []
limit = 0


def trigger(force=False):
    global buffer
    # print(buffer)
    if (force and len(buffer) > 0) or len(buffer) >= BATCH_SIZE:
        hatchet.event.push('dataset:fetch', {
            'dataset': DATASET,
            'meta_items': buffer
        })
        if len(buffer) > 1:
            print(f'Task submitted with {len(buffer)} items.')
        buffer = []


def run_host():
    global buffer
    global limit
    ds = get_dataset(DATASET)
    i = 0
    meta_files = []
    if os.path.isdir(META_PATH):
        for meta_file in os.listdir(META_PATH):
            meta_files.append(os.path.join(META_PATH, meta_file))
    else:
        meta_files.append(META_PATH)
    for meta_file in meta_files:
        if meta_file.endswith('.parquet'):
            meta_items = parse_parquet(meta_file).iterrows()
        else:
            raise ValueError(f'Unsupported file format: {meta_file}')
        for index, row in meta_items:
            i += 1
            row = ds.map_meta(row.to_dict())
            row_snapshot = ds.snapshot(row)
            if ds.exists(row):
                print(f"Skipping existing: {row_snapshot}")
                continue
            print(f"Processing row {index}: {row_snapshot}")
            # print(row)
            buffer.append(row)
            trigger()
            if limit > 0 and i >= limit:
                break
    trigger(force=True)
    print('Done!')


__all__ = [
    'run_host'
]
