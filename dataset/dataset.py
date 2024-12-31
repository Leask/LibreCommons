from lib.psql import get_dataset
from lib.s_three import get_address_by_key
from lib.utilitas import sha256
import json
import os

S3_PATH = 'vintage-450k'  # legacy issue

CC12M_JSONL = {
    'caption': 'caption_llava_short',
    'caption_long': 'caption_llava',
}

I2D_JSON = {
    'origin_hash': 'md5',
}

RULES = {
    'vintage_450k': {
        'fields': {
            'caption': 'long_caption',
            'origin_hash': 'hash',
            'url': 'image_url',
        },
        's3_path': S3_PATH,
    },
    'cc12m_woman': {
        'fields': CC12M_JSONL,
        's3_path': S3_PATH,
    },
    'cc12m_cleaned': {
        'fields': CC12M_JSONL,
        's3_path': 'cc12m_cleaned_v3',
    },
    'cc12m': {
        'fields': {},
        's3_path': 'cc12m_v3',
    },
    'pd12m': {
        's3_path': 'pd12m_v3',
    },
}


def map_field(set_name, meta, field, i2d=False, default=None):
    return meta.get((
        I2D_JSON if i2d else RULES[set_name]
    ).get(field, field), default)


def init(name, i2d=False):
    if name is None:
        raise Exception('Dataset name is required.')
    if RULES.get(name) is None:
        raise Exception(f'Unsupported dataset: {name}')
    if RULES[name].get('fields') is None and not i2d:
        raise Exception(
            f'Only `img2dataset` mode is supported for this dataset: {name}'
        )
    dataset = get_dataset(name)
    dataset.init()

    def get_s3_key(meta):
        if i2d:
            raise Exception(
                'This function is not supported when using `img2dataset` mode.'
            )
        return os.path.join(
            RULES[name].get('s3_path', S3_PATH), f"{meta['hash']}.jpg"
        )

    def get_s3_key_i2d(origin_meta):
        if not i2d:
            raise Exception(
                'This function is only supported when using `img2dataset` mode.'
            )
        return os.path.join(
            RULES[name].get('s3_path', S3_PATH),
            origin_meta['key'][:5], f"{origin_meta['key']}.jpg"
        )

    def map_meta(meta):

        def mf(field, default=None):
            return map_field(name, meta, field, i2d, default)

        url = mf('url')
        if url is None or url == '':
            raise ValueError('URL is required.')
        width, height, ratio, hash = 0, 0, 0, sha256(url)
        origin_storage_id = get_address_by_key(
            get_s3_key_i2d(meta) if i2d else get_s3_key({'hash': hash})
        )
        try:
            width, height = int(meta.get('width')), int(meta.get('height'))
            ratio = width / height
        except Exception as e:
            pass
        return {
            'url': url,
            'caption': mf('caption', ''),
            'caption_long': mf('caption_long', ''),
            'hash': hash,
            'vector': None,
            'origin_hash': mf('origin_hash', ''),
            'origin_width': width,
            'origin_height': height,
            'origin_storage_id': origin_storage_id,
            'processed_storage_id': '',
            'processed_width': 0,
            'processed_height': 0,
            'aspect_ratio': ratio,
            'exif': {} if mf('exif') is None else json.loads(mf('exif')),
        }

    dataset.map_meta = map_meta
    dataset.get_s3_key = get_s3_key
    dataset.get_s3_key_i2d = get_s3_key_i2d
    return dataset


__all__ = [
    'init',
]
