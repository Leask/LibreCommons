#!/usr/bin/env python3

from lib.dataset import init
from lib.embedding import encode
from lib.preprocess import process
from lib.s3 import download_file
from lib.utilitas import json_dumps, sha256
import os
import socket
import tempfile

ds = init('alpha')
tar = init('testing')
limit = 10

hostname = socket.gethostname()
if hostname == 'lambda2':
    print(f'Use GPU 1 only...')
    os.environ["CUDA_VISIBLE_DEVICES"] = "1"

meta_items = ds.query(
    f"SELECT * from {ds.get_table_name()} order by id asc limit %s", (limit,)
)

tar.truncate(force=True)
task_hash = sha256(json_dumps(meta_items))
temp_path = tempfile.TemporaryDirectory(suffix=f'-{task_hash}')
images = []
for meta in meta_items:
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
    end_res = encode([img['image'] for img in images])
except Exception as e:
    print(f'❌ ({snapshot}) Error embedding: {e}')
if end_res is not None:
    for i, img in enumerate(images):
        snapshot = img['meta']['processed_storage_id']
        img['meta']['vector_q4'] = end_res[i].tolist()
        try:
            del img['meta']['source']
            tar.insert(img['meta'])
            print(f'🔥 ({snapshot}) Updated meta.')
        except Exception as e:
            print(f'❌ ({snapshot}) Error updating meta: {e}')
            print(img['meta'])
else:
    print('❌ No embedding result.')
print('👌 Done!')
