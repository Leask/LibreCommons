from lib.psql import batch_insert
from lib.s3 import get_address_by_key as _get_address_by_key, get_url_by_key as _get_url_by_key
import os
import re

S3_BUCKET = 'medpub'
SUB_DIR_PDF = 'oa_pdf'
SUB_DIR_TXT = 'oa_txt'
BATCH_SIZE = 100
buffer = []

def get_address_by_key(sub_dir, rel_path):
    return _get_address_by_key(os.path.join(sub_dir, rel_path), S3_BUCKET)

def get_url_by_key(key):
    return _get_url_by_key(key, S3_BUCKET)

def get_address_by_key_pdf(rel_path):
    return get_address_by_key(SUB_DIR_PDF, rel_path)

def get_url_by_key_pdf(key):
    return get_url_by_key(key)

def get_address_by_key_txt(rel_path):
    return get_address_by_key(SUB_DIR_TXT, rel_path)

def get_url_by_key_txt(key):
    return get_url_by_key(key)

def check_buffer_txt(force=False, source=None, file_path=None):
    global buffer
    if len(buffer) >= BATCH_SIZE or force:
        sql_ins = f"""
        UPDATE ts_medpub SET origin_storage_id_txt = %s
        WHERE article_ids @> %s AND origin_storage_id_txt = ''
        """
        sql_tag = f"""
        UPDATE ts_medpub
        SET tags = tags || '{{"oa": true, "{source}": true}}'::jsonb
        WHERE article_ids @> %s
        AND NOT tags @> '{{"oa": true, "{source}": true}}'::jsonb
        """
        try:
            batch_insert(sql_ins, buffer)
            batch_insert(sql_tag, [[x[1]] for x in buffer])
            print(f'✅ Update {len(buffer)} records')
            if file_path:
                for record in buffer:
                    try:
                        local_path = os.path.join(file_path, record[0].split('/')[-1])
                        if os.path.exists(local_path):
                            os.remove(local_path)
                            print(f'🗑️ Deleted {local_path}')
                    except Exception as e:
                        print(f'⚠️ Failed to delete {local_path}: {e}')
        except Exception as e:
            print(f'❌ Update failed: {e}')
        buffer = []

def fetch_txt(ds, file_path, source):
    global buffer
    with os.scandir(file_path) as entries:
        for entry in entries:
            if entry.name.lower().endswith('.txt'):
                m = re.search(r'PMC(\d+)\.txt$', entry.name)
                if m:
                    pmc_id = m.group(1)
                    rel_path = entry.name
                    s3_key = get_address_by_key_txt(os.path.join(source, rel_path))
                    s3_url = get_url_by_key_txt(s3_key)
                    print(f'🌟 Found {pmc_id} => {s3_url}')
                    buffer.append([
                        s3_key,
                        f'[{{"Value": "PMC{pmc_id}", "IdType": "pmc"}}]',
                    ])
                    check_buffer_txt(force=False, source=source, file_path=file_path)
    check_buffer_txt(force=True, source=source, file_path=file_path)

def check_buffer_pdf(force=False):
    global buffer
    if len(buffer) >= BATCH_SIZE or force:
        sql_ins = f"""
        UPDATE ts_medpub SET origin_storage_id_pdf = %s
        WHERE article_ids @> %s AND origin_storage_id_pdf = ''
        """
        sql_tag = f"""
        UPDATE ts_medpub SET tags = tags || '{{"oa": true}}'::jsonb
        WHERE article_ids @> %s AND NOT tags @> '{{"oa": true}}'::jsonb
        """
        try:
            batch_insert(sql_ins, buffer)
            batch_insert(sql_tag, [[x[1]] for x in buffer])
            print(f'✅ Update {len(buffer)} records')
        except Exception as e:
            print(f'❌ Update failed: {e}')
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
                        ])
                        check_buffer_pdf(force=False)
    check_buffer_pdf(force=True)

def fetch_tar(ds, file_path):
    print("fetching medpub tar")
    pass

__all__ = [
    'fetch_txt',
    'fetch_pdf',
    'fetch_tar'
]
