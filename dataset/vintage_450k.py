from lib.psql import get_dataset
from lib.utilitas import sha256
import os

DATASET = 'vintage_450k'
S3_PATH = 'vintage-450k'  # legacy issue


def get_s3_key(meta):
    return os.path.join(S3_PATH, f"{meta['hash']}.jpg")


def map_meta(meta):
    width, height, ratio = 0, 0, 0
    try:
        width, height = int(meta['width']), int(meta['height'])
        ratio = width / height
    except Exception as e:
        pass
    return {
        'url': meta['image_url'],
        'caption': '' if meta['long_caption'] is None else meta['long_caption'],
        'hash': sha256(meta['image_url']),
        'vector': None,
        'origin_hash': '' if meta['hash'] is None else meta['hash'],
        'origin_width': width,
        'origin_height': height,
        'origin_storage_id': '',
        'processed_storage_id': '',
        'processed_width': 0,
        'processed_height': 0,
        'aspect_ratio': ratio,
    }


dataset = get_dataset(DATASET)
dataset.init()
dataset.map_meta = map_meta
dataset.get_s3_key = get_s3_key


__all__ = [
    'dataset',
]
