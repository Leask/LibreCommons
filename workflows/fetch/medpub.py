from pymysql import DATE
from lib.s3 import get_address_by_key as _get_address_by_key, get_url_by_key as _get_url_by_key
from lib.psql import batch_insert
import os
import re

S3_BUCKET = 'medpub'
SUB_DIR_PDF = 'oa_pdf'
BATCH_SIZE = 1000
buffer = []

def get_address_by_key(sub_dir, rel_path):
    return _get_address_by_key(os.path.join(sub_dir, rel_path), S3_BUCKET)

def get_url_by_key(key):
    return _get_url_by_key(key, S3_BUCKET)

def get_address_by_key_pdf(rel_path):
    return get_address_by_key(SUB_DIR_PDF, rel_path)

def get_url_by_key_pdf(key):
    return get_url_by_key(key)

def fetch_txt(ds, file_path):
    print("fetching medpub txt")
    pass

def check_buffer(force=False):
    global buffer
    if len(buffer) >= BATCH_SIZE or force:
        sql = f"""
        UPDATE ts_medpub
        SET origin_storage_id_pdf = %s
        WHERE article_ids @> %s
        AND origin_storage_id_pdf != %s
        """
        batch_insert(sql, buffer)
        sql = f"""
        UPDATE ts_medpub
        SET tags = array_append(tags, %s)
        WHERE article_ids @> %s
        AND NOT tags @> ARRAY[%s]
        """
        batch_insert(sql, [['oa', x[1], 'oa'] for x in buffer])
        print(f'✅ Update {len(buffer)} records')
        buffer = []

def fetch_pdf(ds, file_path):
    global buffer
    for first_level in sorted(os.listdir(file_path)):
        first_path = os.path.join(file_path, first_level)
        if not os.path.isdir(first_path):
            continue
        for second_level in sorted(os.listdir(first_path)):
            second_path = os.path.join(first_path, second_level)
            if not os.path.isdir(second_path):
                continue
            for filename in sorted(os.listdir(second_path)):
                if filename.lower().endswith('.pdf'):
                    m = re.search(r'PMC(\d+)\.pdf$', filename)
                    if m:
                        pmc_id = m.group(1)
                        rel_path = os.path.join(first_level, second_level, filename)
                        s3_key = get_address_by_key_pdf(rel_path)
                        s3_url = get_url_by_key_pdf(s3_key)
                        print(f'🌟 Found {pmc_id} => {s3_url}')
                        buffer.append([
                            s3_key,
                            f'[{{"Value": "PMC{pmc_id}", "IdType": "pmc"}}]',
                            s3_key
                        ])
                        check_buffer(force=False)
    check_buffer(force=True)

def fetch_tar(ds, file_path):
    print("fetching medpub tar")
    pass

__all__ = [
    'fetch_txt',
    'fetch_pdf',
    'fetch_tar'
]
