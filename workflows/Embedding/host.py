from dataset import get_dataset
from lib.embedding import BATCH_SIZE
from lib.hatchet import push_dataset_event

# Done!
# DATASET = 'vintage_450k'
# DATASET = 'cc12m_woman'
# DATASET = 'wikipedia_featured'

# Processing!
DATASET = 'cc12m_cleaned'
# DATASET = 'cc12m'
# DATASET = 'pd12m'


buffer = []
ds = get_dataset(DATASET)
last_item = 3000000  # cc12m_cleaned
# last_item = 0
limit = 1000000


def trigger(force=False):
    global buffer
    if force or len(buffer) >= BATCH_SIZE:
        push_dataset_event('embedding', DATASET, buffer)
        buffer = []


def get_unprocessed():
    return ds.get_unprocessed(limit=BATCH_SIZE, offset=last_item)


def run_host():
    global buffer
    global last_item
    i = 0
    meta_items = get_unprocessed()
    while len(meta_items) > 0:
        should_break = False
        for meta in meta_items:
            i += 1
            last_item = meta['id']
            meta_snapshot = ds.snapshot(meta)
            print(f"Processing row {i} - {last_item}: {meta_snapshot}")
            # print(row)
            buffer.append({
                'id': meta['id'],
                'hash': meta['hash'],
                'origin_storage_id': meta['origin_storage_id'],
            })
            trigger()
            if i >= limit > 0:
                should_break = True
                break
        if should_break:
            break
        meta_items = get_unprocessed()
    trigger(force=True)
    print('Done!')


__all__ = [
    'run_host'
]
