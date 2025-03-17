from lib.dataset import init
from lib.embedding import BATCH_SIZE
from lib.hatchet import push_dataset_event
from lib.utilitas import sha256

DATASET = 'wikipedia_en'

buffer = []
ds = init(DATASET)
last_item = 2419323
limit = 0


def trigger(force=False):
    global buffer
    if force or len(buffer) >= BATCH_SIZE:
        push_dataset_event('embedding_text', 'text_0000001_en', buffer)
        buffer = []


def get_unprocessed():
    return ds.query(
        sql=f"SELECT id, origin_storage_id FROM {ds.get_table_name()} WHERE namespace = 'Page' AND redirecturl = '' AND id > {last_item} ORDER BY id ASC LIMIT {BATCH_SIZE}"
    )
    # return ds.get_unprocessed(limit=BATCH_SIZE, offset=last_item)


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
            # print(meta)
            buffer.append({
                'id': meta['id'],
                'hash': sha256(meta['origin_storage_id']),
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
