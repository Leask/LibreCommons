# @todo: this file needs to upgrade!

from lib.milvus import CollectionSchema, connect, FieldId, FieldVarchar, \
    FieldVector, FieldInt64, FieldFloat, HNSW_PARAMS, prepare_index_params
from lib.utilitas import sha256
import json
import os

BASE_DIR = '/Volumes/Ann/T'
DATA_SET = 'wiki_ft'
MAX_TXT_LENGTH = 51200  # 65535 but encoded in json
SERVER_HOST = 'http://192.168.1.81:19530'
COLLECTION_NAME = 'wikipedia_featured'


fields = [
    FieldId(),
    FieldVarchar('url'),
    FieldVarchar('hash', 64),
    FieldVarchar('title'),
    FieldVarchar('parsed_title'),
    FieldVarchar('description'),
    FieldVarchar('caption'),
    FieldVarchar('headings'),
    FieldVector('features'),
    FieldVarchar('page_title'),
    FieldInt64('page_id'),
    FieldVarchar('page_url'),
    FieldVarchar('wikitext'),
    FieldVector('vector', dim=768),
    FieldVarchar('origin_storage_id'),
    FieldInt64('origin_width'),
    FieldInt64('origin_height'),
    FieldVarchar('processed_storage_id'),
    FieldInt64('processed_width'),
    FieldInt64('processed_height'),
    FieldFloat('aspect_ratio')
]


schema = CollectionSchema(fields, description="Wikipedia featured images.")

index_params = prepare_index_params()

index_params.add_index(
    field_name='vector',
    metric_type='COSINE',
    index_type='HNSW',
    params=HNSW_PARAMS
)

index_params.add_index(
    field_name='features',
    metric_type='COSINE',
    index_type='HNSW',
    params=HNSW_PARAMS
)

# Init Milvus client
client = connect(SERVER_HOST)

# check if the collection exists
# Create the collection
if not client.has_collection(COLLECTION_NAME):
    client.create_collection(
        collection_name=COLLECTION_NAME,
        schema=schema,
        enable_dynamic_field=True,
    )

client.create_index(COLLECTION_NAME, index_params)

# Load the collection
client.load_collection(COLLECTION_NAME)


def get_folders():
    results = []
    folders = sorted(os.listdir(os.path.join(BASE_DIR, DATA_SET)))
    for folder in folders:
        if folder == '.DS_Store':
            continue
        print(f'Loading: {folder}')
        results.append(folder)
    return results


def hash_exists(hash_value):
    results = client.query(
        collection_name=COLLECTION_NAME,
        filter=f"hash == '{hash_value}'",
        output_fields=["hash"]
    )
    return len(results) > 0


def merge_meta(meta, wiki):
    url = meta['url']
    hash = sha256(url)
    if hash_exists(hash):
        print(f'Already encoded, skipped: {url}')
        return None
    # hashed file path
    dir1 = hash[:2]
    dir2 = hash[2:4]
    origin_filename = os.path.join(dir1, dir2, f'{hash}.jpg')
    processed_filename = os.path.join(dir1, dir2, f'{hash}_processed.jpg')
    title = meta.get('title', '')
    parsed_title = meta.get('parsed_title', '')
    description = meta.get('description', '')
    caption = meta.get('caption', '')
    headings = json.dumps(meta.get('headings', ''), ensure_ascii=False)
    features = [float(f) for f in meta['features']]  # 将字符串数组转换为 float 数组
    page_title = wiki['title']
    page_id = wiki['id']
    page_url = wiki['url']
    wikitext = wiki['wikitext'][:MAX_TXT_LENGTH].strip()
    filepath = os.path.join(BASE_DIR, 'download', DATA_SET, origin_filename)
    if not os.path.exists(filepath):
        print(f"File failed: {url}")
        return None
    print(f"File is ready: {filepath}")
    # return meta
    return {
        'filepath': filepath,
        'meta': {
            'url': url,
            'hash': hash,
            'title': title,
            'parsed_title': parsed_title,
            'description': description,
            'caption': caption,
            'headings': headings,
            'features': features,
            'page_title': page_title,
            'page_id': page_id,
            'page_url': page_url,
            'wikitext': wikitext,
            'origin_storage_id': origin_filename,
            'processed_storage_id': processed_filename,
        }
    }


last_finished = 0


def work(processor):
    folders = get_folders()
    total_count, success_count, failed_count = 0, 0, 0
    for folder in folders:
        wiki = json.loads(json.load(open(
            os.path.join(BASE_DIR, DATA_SET, folder, 'text.json')
        )))
        metas = json.loads(json.load(open(
            os.path.join(BASE_DIR, DATA_SET, folder, 'img', 'meta.json')
        )))
        for meta in metas['img_meta']:
            total_count += 1
            if total_count < last_finished:
                continue
            mt_res = merge_meta(meta, wiki)
            print(f"Processing: {total_count}")
            if mt_res is None:
                failed_count += 1
                continue
            ps_res = processor(mt_res)
            if ps_res is None:
                failed_count += 1
                continue
            success_count += 1
    return {
        'total': total_count,
        'success': success_count,
        'failed': failed_count,
    }


__all__ = [
    'BASE_DIR',
    'COLLECTION_NAME'
    'DATA_SET',
    'get_folders',
    'client',
    'work',
]
