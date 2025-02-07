#!/usr/bin/env python3

from lib.dataset import init
from lib.embedding import encode_text, init as init_embedding
from lib.preprocess import process
from lib.s3 import download_file, get_url_by_key
from lib.utilitas import json_dumps, sha256
import os
import socket
import sys
import tempfile

prompt = 'cat'
ds = init('testing')

init_embedding(q4=True)
print('Using Q4.')
text_embedding = encode_text([prompt])[0]
resp = ds.query(
    f'SELECT id, processed_storage_id FROM {ds.get_table_name()} ORDER BY (vector_q4 <=> %s) ASC LIMIT 10',
    (text_embedding,)
)
resp = [{
    'id': x['id'], 'url': get_url_by_key(x['processed_storage_id'])
} for x in resp]

for i, x in enumerate(resp):
    print(f'{i + 1}. {x["url"]}')

init_embedding(q4=False)
print('Using FP16.')
text_embedding = encode_text([prompt])[0]
resp = ds.query(
    f'SELECT id, processed_storage_id FROM {ds.get_table_name()} ORDER BY (vector <=> %s) ASC LIMIT 10',
    (text_embedding,)
)
resp = [{
    'id': x['id'], 'url': get_url_by_key(x['processed_storage_id'])
} for x in resp]

for i, x in enumerate(resp):
    print(f'{i + 1}. {x["url"]}')
