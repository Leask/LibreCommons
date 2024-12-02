from hatchet import hatchet
from lib.parse_meta import meta
from lib.utilitas import json_dumps
import os

DATASET = 'vintage-450k'

last_item = 0
batch_size = 10


def trigger(meta_items):
    hatchet.event.push('dataset:fetch', {
        'dataset': DATASET,
        'meta_items': meta_items
    })


def run():
    buffer = []
    for index, row in meta.iterrows():
        row = row.to_dict()
        print(f"Processing row {index}: {row['image_url']}")
        # print(row)
        buffer.append(row)
        if len(buffer) >= batch_size:
            trigger(buffer)
            buffer = []
    trigger(buffer)
    buffer = []


if __name__ == '__main__':
    run()
