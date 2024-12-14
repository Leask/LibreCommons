from dataset import get_dataset
from lib.hatchet import push_dataset_event
from lib.meta import parse_parquet
import os

DATASET = 'vintage_450k'
META_PATH = '/Volumes/Ann/Datasets/meta/vintage_450k/meta.parquet'

BATCH_SIZE = 1

buffer = []
ds = get_dataset(DATASET)
# last_item = 0
limit = 0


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
