from lib.psql import get_dataset
from lib.utilitas import sha256
import json
import os

S3_PATH = 'vintage-450k'  # legacy issue

CC12M_JSONL = {
    'caption': 'caption_llava_short',
    'caption_long': 'caption_llava',
}

RULES = {
    'vintage_450k': {
        'caption': 'long_caption',
        'origin_hash': 'hash',
        'url': 'image_url',
    },
    'cc12m_woman': CC12M_JSONL,
    'cc12m_cleaned': CC12M_JSONL,
}


def map_field(set_name, meta, field, default=None):
    return meta.get(RULES[set_name].get(field, field), default)


def init(name):
    if name is None:
        raise Exception('Dataset name is required.')
    dataset = get_dataset(name)
    dataset.init()

    def get_s3_key(meta):
        return os.path.join(S3_PATH, f"{meta['hash']}.jpg")

    def map_field_ins(meta, field, default=None):
        return map_field(name, meta, field, default)

    def map_meta(meta):

        def mf(field, default=None):
            return map_field_ins(meta, field, default)

        url = mf('url')
        if url is None or url == '':
            raise ValueError('URL is required.')
        width, height, ratio = 0, 0, 0
        try:
            width, height = int(meta.get('width')), int(meta.get('height'))
            ratio = width / height
        except Exception as e:
            pass
        return {
            'url': url,
            'caption': mf('caption', ''),
            'caption_long': mf('caption_long', ''),
            'hash': sha256(url),
            'vector': None,
            'origin_hash': mf('origin_hash', ''),
            'origin_width': width,
            'origin_height': height,
            'origin_storage_id': '',
            'processed_storage_id': '',
            'processed_width': 0,
            'processed_height': 0,
            'aspect_ratio': ratio,
            'exif': {} if mf('exif') is None else json.loads(mf('exif')),
        }

    dataset.map_meta = map_meta
    dataset.get_s3_key = get_s3_key
    return dataset


__all__ = [
    'init',
]
