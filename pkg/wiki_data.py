import hashlib
import json
import os

BASE_DIR = '/Volumes/Ann/T'
DATA_SET = 'wiki_ft'


def calculate_sha256(url):
    return hashlib.sha256(url.encode('utf-8')).hexdigest()


def get_folders():
    results = []
    folders = os.listdir(os.path.join(BASE_DIR, DATA_SET))
    for folder in folders:
        if folder == '.DS_Store':
            continue
        print(f'Loading: {folder}')
        results.append(folder)
    return results


def merge_meta(meta, wiki):
    url = meta['url']
    hash = calculate_sha256(url)
    filename = f'{hash}.jpg'
    # Skip if hash already exists
    # if hash_exists(hash):
    #     print(f"< {url} skipping, already downloaded.")
    #     return None
    title = meta.get('title', '')
    parsed_title = meta.get('parsed_title', '')
    description = meta.get('description', '')
    caption = meta.get('caption', '')
    headings = json.dumps(meta.get('headings', ''), ensure_ascii=False)
    features = [float(f) for f in meta['features']]  # 将字符串数组转换为 float 数组
    page_title = wiki['title']
    page_id = wiki['id']
    page_url = wiki['url']
    wikitext = wiki['wikitext']
    # hashed file path
    dir1 = hash[:2]
    dir2 = hash[2:4]
    filepath = os.path.join(
        BASE_DIR, 'download', DATA_SET, dir1, dir2, filename
    )
    print(filepath)
    if not os.path.exists(filepath):
        print(f"File failed: {url}")
        return None
    print(f"File OK: {filepath}")
    # return meta
    return {
        "url": url,
        "hash": hash,
        "filename": filename,
        "title": title,
        "parsed_title": parsed_title,
        "description": description,
        "caption": caption,
        "headings": headings,
        "features": features,
        "page_title": page_title,
        "page_id": page_id,
        "page_url": page_url,
        "wikitext": wikitext,
    }


def work(processor):
    folders = get_folders()
    success_count, failed_count = 0, 0
    for folder in folders:
        wiki = json.loads(json.load(open(
            os.path.join(BASE_DIR, DATA_SET, folder, 'text.json')
        )))
        metas = json.loads(json.load(open(
            os.path.join(BASE_DIR, DATA_SET, folder, 'img', 'meta.json')
        )))
        for meta in metas['img_meta']:
            mt_res = merge_meta(meta, wiki)
            if mt_res is None:
                failed_count += 1
                continue
            ps_res = processor(mt_res)
            if ps_res is None:
                failed_count += 1
                continue
            success_count += 1
    return {
        'total': success_count + failed_count,
        'success': success_count,
        'failed': failed_count,
    }


__all__ = [
    'get_folders',
    'work',
]
