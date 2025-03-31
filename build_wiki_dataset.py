from lib.dataset import init
from lib.utilitas import write_jsonl
from lib.s3 import download_file

BATCH_SIZE = 1000
MIN_PAGE_LENGTH = 100
last_item = 0
count = 0
target = 1000 * 1000  # 1 million
filename = 'wiki_dataset.jsonl'

ds = init('wikipedia_en')


def get_next_batch():
    return ds.query(
        f"SELECT id, origin_storage_id FROM {ds.get_table_name()}"
        + ' WHERE namespace = %s AND redirecturl = %s'
        + ' AND id > %s ORDER BY id ASC LIMIT %s',
        ('Page', '', last_item, BATCH_SIZE)
    )


def build_dataset():
    global count
    global last_item
    while count < target:
        batch = get_next_batch()
        if len(batch) == 0:
            break
        for item in batch:
            if count >= target:
                break
            print(item)
            content = download_file(item['origin_storage_id'], parse_json=True)
            if len(content.get('text', '')) < MIN_PAGE_LENGTH:
                print(f'Skipping {item["id"]} because it is too short')
                continue
            print(f'Writing {item["id"]} => {filename}')
            write_jsonl([{
                'id': item['id'], 'contents': content['text']
            }], filename, append=True)
            last_item = item['id']
            count += 1
    print(f'Total items: {count}')


if __name__ == '__main__':
    build_dataset()
