from lib.embedding import BATCH_SIZE, encode
from lib.preprocess import process
from lib.utilitas import write_image
from pkg.ext_wikift import client, COLLECTION_NAME
from pkg.data_wiki import BASE_DIR, DATA_SET, get_folders, work
import os

# Count the number of entries in the collection
# count = client.query(collection_name=COLLECTION_NAME,
#                      output_fields=["*"], limit=1)
# print(count)

DOWNLOAD_DIR = os.path.join(BASE_DIR, 'download', DATA_SET)
PROCESSED_DIR = os.path.join(BASE_DIR, 'processed', DATA_SET)


images = []


def run_embedding(force=False):
    if (force == True or len(images) >= BATCH_SIZE) and len(images) > 0:
        print('Embedding images...')
        end_res = encode([img['image'] for img in images])
        metas = []
        for i, img in enumerate(images):
            img['meta']['vector'] = end_res[i].tolist()
            metas.append(img['meta'])
            client.insert(collection_name=COLLECTION_NAME, data=metas)
        images.clear()


def processor(meta):
    # print(meta)
    ps_result = process(meta['filepath'])
    if ps_result is None:
        return None
    meta['meta'].update(ps_result['meta'])
    file_path = os.path.join(DOWNLOAD_DIR, meta['meta']['origin_storage_id'])
    if ps_result['processed']:
        file_path = os.path.join(
            PROCESSED_DIR, meta['meta']['processed_storage_id']
        )
        write_image(ps_result['processed_image'], file_path)
    if not os.path.exists(file_path):
        return None
    images.append({
        'image': ps_result['processed_image'],
        'meta': meta['meta'],
    })
    run_embedding()


work(processor)
run_embedding(force=True)
