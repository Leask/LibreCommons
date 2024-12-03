from ext import get_ext
from lib.hatchet import hatchet
from lib.meta import parse_parquet
from lib.utilitas import json_dumps
import os

DATASET = 'vintage-450k'
META_PATH = '/Volumes/Ann/T/vintage-450k.parquet'
# DATASET = 'VTSNLP'
# META_PATH = '/Volumes/Ann/T/VTSNLP'

last_item = 0
batch_size = 100
buffer = []
limit = 0


def trigger(meta_items):
    global buffer
    hatchet.event.push('dataset:fetch', {
        'dataset': DATASET,
        'meta_items': meta_items
    })
    buffer = []


def run_host():
    global buffer
    global limit
    ext = get_ext(DATASET)
    i = 0
    meta_files = []
    if os.path.isdir(META_PATH):
        for meta_file in os.listdir(META_PATH):
            meta_files.append(os.path.join(META_PATH, meta_file))
    else:
        meta_files.append(META_PATH)
    for meta_file in meta_files:
        meta_items = None
        if meta_file.endswith('.parquet'):
            meta_items = parse_parquet(meta_file).iterrows()
        else:
            raise ValueError(f'Unsupported file format: {meta_file}')
        for index, row in meta_items:
            i += 1
            row = row.to_dict()
            row_snapshot = row.get('url') \
                or row.get('image_url') \
                or f'{json_dumps(row)[:100]}...'
            if ext.exists(row):
                print(f"Skipping existing: {row_snapshot}")
                continue
            print(f"Processing row {index}: {row_snapshot}")
            # print(row)
            buffer.append(row)
            if len(buffer) >= batch_size:
                trigger(buffer)
            if limit > 0 and i >= limit:
                break
    trigger(buffer)
    print('Done!')


__all__ = [
    'run_host'
]
