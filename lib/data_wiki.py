from lib.db_wikift import client, COLLECTION_NAME
import hashlib
import json
import os

BASE_DIR = '/Volumes/Ann/T'
DATA_SET = 'wiki_ft'
MAX_TXT_LENGTH = 51200  # 65535 but encoded in json


def calculate_sha256(url):
    return hashlib.sha256(url.encode('utf-8')).hexdigest()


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
    hash = calculate_sha256(url)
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
    'DATA_SET',
    'get_folders',
    'work',
]
