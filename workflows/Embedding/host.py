from dataset import get_dataset
from lib.embedding import BATCH_SIZE
from lib.hatchet import hatchet
from lib.utilitas import json_dumps

DATASET = 'vintage_450k'
META_PATH = '/Volumes/Ann/Datasets/meta/vintage-450k/meta.parquet'

last_item = 0
buffer = []
limit = 100
last_processed = 0


def trigger():
    global buffer
    # print(meta_items)
    if len(buffer) > 0:
        hatchet.event.push('dataset:embedding', {
            'dataset': DATASET,
            'meta_items': buffer
        })
        print(f'Task submitted with {len(buffer)} items.')
        buffer = []


def run_host():
    global buffer
    global limit
    global last_processed
    ds = get_dataset(DATASET)
    i = 0
    meta_items = ds.get_unprocessed(limit=BATCH_SIZE, offset=last_processed)
    while len(meta_items) > 0:
        should_break = False
        for meta_item in meta_items:
            i += 1
            last_processed = meta_item['id']
            meta_snapshot = meta_item.get('origin_storage_id') \
                or meta_item.get('id') \
                or f'{json_dumps(meta_item)[:100]}...'
            print(f"Processing row {i}: {meta_snapshot}")
            # print(row)
            del meta_item['aspect_ratio']
            del meta_item['vector']
            buffer.append(meta_item)
            if len(buffer) >= BATCH_SIZE:
                trigger()
            if limit > 0 and i >= limit:
                should_break = True
                break
        if should_break:
            break
        meta_items = ext.get_unprocessed(
            limit=BATCH_SIZE, offset=last_processed + 1
        )
    trigger()
    print('Done!')


__all__ = [
    'run_host'
]
