from lib.hatchet import hatchet
from lib.meta import parse_parquet
from lib.utilitas import json_dumps
import os

DATASET = 'vintage-450k'
META_FILE = '/Volumes/Ann/T/vintage-450k.parquet'

last_item = 0
batch_size = 10
buffer = []


def trigger(meta_items):
    global buffer
    print(len(buffer))
    # hatchet.event.push('dataset:fetch', {
    #     'dataset': DATASET,
    #     'meta_items': meta_items
    # })
    buffer = []


def run_host():
    for index, row in parse_parquet(META_FILE).iterrows():
        global buffer
        row = row.to_dict()
        print(f"Processing row {index}: {row['image_url']}")
        # print(row)
        buffer.append(row)
        if len(buffer) >= batch_size:
            trigger(buffer)
    trigger(buffer)


__all__ = [
    'run_host'
]
