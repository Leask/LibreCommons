from lib.milvus import FieldId, FieldVarchar, FieldVector, FieldInt64, \
    FieldFloat, HNSW_PARAMS, init
from lib.utilitas import sha256
import numpy
import os

# https://huggingface.co/datasets/SilentAntagonist/vintage-photography-450k-high-quality-captions
DATASET = 'vintage-450k'
COLLECTION_NAME = 'vintage_450k'
DESCRIPTION = 'Vintage_450k images.'

FIELDS = [
    FieldId(),
    FieldVarchar('url'),
    FieldVarchar('origin_hash', 8),
    FieldVarchar('hash', 64),
    FieldVarchar('caption'),
    FieldVector('vector', dim=768),
    FieldInt64('origin_width'),
    FieldInt64('origin_height'),
    FieldVarchar('origin_storage_id'),
    FieldVarchar('processed_storage_id'),
    FieldInt64('processed_width'),
    FieldInt64('processed_height'),
    FieldFloat('aspect_ratio')
]

res_init = init(COLLECTION_NAME, FIELDS, DESCRIPTION, [{
    'field': 'vector', 'metric': 'COSINE',
    'type': 'HNSW', 'params': HNSW_PARAMS,
}, {
    'field': 'id', 'metric': None,
    'type': 'STL_SORT', 'params': None,
}, {
    'field': 'hash', 'metric': None,
    'type': 'Trie', 'params': None,
}, {
    'field': 'origin_storage_id', 'metric': None,
    'type': 'Trie', 'params': None,
}, {
    'field': 'processed_storage_id', 'metric': None,
    'type': 'Trie', 'params': None,
}])

client, get_unprocessed, insert, query, hash_exists, upsert, url_exists = \
    res_init['client'], res_init['get_unprocessed'], res_init['insert'], \
    res_init['query'], res_init['hash_exists'], res_init['upsert'], \
    res_init['url_exists']


def exists(row):
    return url_exists(row['image_url'])


def map_meta(meta):
    hash = sha256(meta['image_url'])
    ratio = 0
    try:
        ratio = int(meta['width']) / int(meta['height'])
    except Exception as e:
        pass
    return {
        's3_key': os.path.join(DATASET, f'{hash}.jpg'),
        'meta': {
            'url': meta['image_url'],
            'caption': meta['long_caption'],
            'hash': hash,
            'vector': numpy.zeros(768).tolist(),
            'origin_hash': '' if meta['hash'] is None else meta['hash'][0:8],
            'origin_width': meta['width'],
            'origin_height': meta['height'],
            'origin_storage_id': '',
            'processed_storage_id': '',
            'processed_width': 0,
            'processed_height': 0,
            'aspect_ratio': ratio,
        }
    }


__all__ = [
    'client',
    'get_unprocessed',
    'exists',
    'hash_exists',
    'insert',
    'map_meta',
    'query',
    'url_exists',
]
