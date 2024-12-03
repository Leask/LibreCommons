from ext import get_ext
from lib.hatchet import hatchet
from lib.meta import parse_parquet

DATASET = 'vintage-450k'
META_FILE = '/Volumes/Ann/T/vintage-450k.parquet'

last_item = 0
batch_size = 10
buffer = []
limit = 10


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
    for index, row in parse_parquet(META_FILE).iterrows():
        i += 1
        if ext.url_exists(row['image_url']):
            print(f"Skipping existing url: {row['image_url']}")
            continue
        row = row.to_dict()
        print(f"Processing row {index}: {row['image_url']}")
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
