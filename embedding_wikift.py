from lib.preprocess import process
from lib.utilitas import write_image
from pkg.wiki_data import BASE_DIR, DATA_SET, get_folders, work
import os


# from concurrent.futures import as_completed, ThreadPoolExecutor
# from pkg.db_wikift import client, COLLECTION_NAME
# from queue import Queue
# import csv
# import hashlib
# import json
# import requests
# import sys


# Count the number of entries in the collection
# count = client.query(collection_name=COLLECTION_NAME,
#                      output_fields=["*"], limit=1)
# print(count)

BATCH_SIZE = 32
PROCESSED_DIR = os.path.join(BASE_DIR, 'processed', DATA_SET)


images = []


def run_embedding(force=False):
    if force == True or len(images) >= 32:
        print('Embedding images...')
        # encode images


def processor(meta):
    # print(meta)
    ps_result = process(meta['filepath'])
    if ps_result is None:
        return None
    meta['meta'].update(ps_result['meta'])
    if ps_result['processed']:
        print(os.path.join(PROCESSED_DIR,
              meta['meta']['processed_storage_id']))
        res = write_image(
            ps_result['processed_image'],
            os.path.join(PROCESSED_DIR, meta['meta']['processed_storage_id'])
        )
        images.append({
            'image': ps_result['processed_image'],
            'meta': meta['meta'],
        })
    run_embedding()
    # FieldVector('vector', dim=768),


work(processor)
run_embedding(force=True)
