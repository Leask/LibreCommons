#!/usr/bin/env python3

from lib.dataset import init
from lib.embedding import encode_image, init as init_embedding
from lib.preprocess import process
from lib.s3 import download_file
from lib.utilitas import json_dumps, sha256
import os
import socket
import sys
import tempfile

sys.exit(0)

ds = init('alpha')
tar = init('testing')
batch_size = 100
i = 0
last_id = 0
limit = 1000 * 10

init_embedding(q4=True)
tar.truncate(force=True)

hostname = socket.gethostname()
if hostname == 'lambda2':
    print(f'Use GPU 1 only...')
    os.environ["CUDA_VISIBLE_DEVICES"] = "1"


def run():
    global i
    global last_id
    meta_items = ds.query(
        f"SELECT * from {ds.get_table_name()} WHERE id > %s order by id asc limit %s",
        (last_id, batch_size)
    )

    task_hash = sha256(json_dumps(meta_items))
    temp_path = tempfile.TemporaryDirectory(suffix=f'-{task_hash}')
    images = []
    for meta in meta_items:
        i += 1
        last_id = meta['id']
        snapshot = ds.snapshot(meta)
        print(f'✨ Processing item: {snapshot}')
        s3_address = meta['processed_storage_id']
        meta['hash'] = sha256(meta['url'])
        filename = os.path.join(temp_path.name, f"{meta['hash']}.jpg")
        try:
            download_file(s3_address, filename)
            print(f'Downloaded {s3_address} to: {filename}')
            ps_result = process(filename)
            images.append({
                'image': ps_result['processed_image'],
                'id': meta['id'], 'meta': meta,
            })
        except Exception as e:
            print(f'❌ ({snapshot}) {e}')
            continue
    end_res = None
    try:
        print('Embedding images...')
        snapshot = json_dumps([img['id'] for img in images])
        end_res = encode_image([img['image'] for img in images])
    except Exception as e:
        print(f'❌ ({snapshot}) Error embedding: {e}')
    if end_res is not None:
        for i, img in enumerate(images):
            snapshot = img['meta']['processed_storage_id']
            img['meta']['vector_q4'] = end_res[i].tolist()
            try:
                del img['meta']['source']
                del img['meta']['id']
                tar.insert(img['meta'])
                print(f'🔥 ({snapshot}) Updated meta.')
            except Exception as e:
                print(f'❌ ({snapshot}) Error updating meta: {e}')
                print(img['meta'])
    else:
        print('❌ No embedding result.')


while i < limit:
    run()

print('👌 Done!')
