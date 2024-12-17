from lib.psql import get_dataset
from lib.s_three import get_address_by_key
from lib.utilitas import sha256
import json
import os

DATASET_CONFIG = {
    'cc12m': {
        'path': 'download/cc12m_jpg',  # legacy issue
    },
    'cc12m_cleaned': {
        'path': 'download/cc12m_cleaned_jpg',  # legacy issue
    },
    'cc12m_woman': {
        'path': 'download/cc12m_woman_jpg',  # legacy issue
    }
}


def init(name):
    if name is None:
        raise Exception('Dataset name is required.')
    if name not in DATASET_CONFIG:
        raise Exception(f'Unsupported dataset: {name}')
    config = DATASET_CONFIG[name]
    dataset = get_dataset(name)
    dataset.init()

    def get_s3_key(meta):
        return os.path.join(
            config['path'], f"{meta['key'][:5]}", f"{meta['key']}.jpg"
        )

    def map_meta(meta):
        width, height, ratio = 0, 0, 0
        try:
            width, height = int(meta['width']), int(meta['height'])
            ratio = width / height
        except Exception as e:
            pass
        return {
            'url': meta['url'],
            'caption': '' if meta['caption'] is None else meta['caption'],
            'hash': sha256(meta['url']),
            'vector': None,
            'origin_hash': '' if meta['md5'] is None else meta['md5'],
            'origin_width': width,
            'origin_height': height,
            'origin_storage_id': get_address_by_key(get_s3_key(meta)),
            'processed_storage_id': '',
            'processed_width': 0,
            'processed_height': 0,
            'aspect_ratio': ratio,
            'exif': {} if meta.get('exif') is None else json.loads(meta['exif']),
        }

    dataset.map_meta = map_meta
    dataset.get_s3_key = get_s3_key
    return dataset


__all__ = [
    'init',
]
