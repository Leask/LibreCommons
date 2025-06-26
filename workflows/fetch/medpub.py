from lib.coordination import heartbeat
from lib.psql import batch_insert
from lib.s3 import get_address_by_key as _get_address_by_key, get_url_by_key as _get_url_by_key
from lib.utilitas import run
import os
import re
import shutil

S3_ENDPOINT = os.getenv('S3_ENDPOINT') or None
S3_BUCKET = 'medpub'
SUB_DIR_PDF = 'oa_pdf'
SUB_DIR_TXT = 'oa_txt'
SUB_DIR_TAR = 'oa_package'
BATCH_SIZE = 100
FETCH_PASS = 2
LIVE_TIME = 60 * 60 # * 24 # 24 hours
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


def find_tar_files(directory):
    tar_files = []
    for root, _, files in os.walk(directory):
        for file in files:
            if file.lower().endswith('.tar.gz'):
                tar_files.append(os.path.join(root, file))
    return tar_files


def check_buffer_tar(force=False):
    global buffer
    if len(buffer) >= BATCH_SIZE or force:
        sql_ins = f"""
        UPDATE ts_medpub SET origin_storage_id_tar = %s
        WHERE article_ids @> %s AND origin_storage_id_tar = ''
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
            return False
        buffer = []
    return True


def get_unprocessed_tar(file_path):
    name = 'MEDPUB_TAR_FETCH'
    worker_count, worker_order, _ = heartbeat(name, live_time=LIVE_TIME)
    # worker_count, worker_order, _ = 1, 0, False
    for first_level in sorted(os.listdir(file_path)):
        if len(first_level) == 2 \
            and os.path.isdir(os.path.join(file_path, first_level)) \
            and int(first_level, 16) % worker_count == worker_order:
            return first_level
    return None


def fetch_tar(ds, file_path):
    # '00', '01', '02', '03', '04', '05', '06', '07', '08', '09', '0a', '0b', '0c', '0d', '0e', '0f',
    # '10', '11', '12', '13', '14', '15', '16', '17', '18', '19', '1a', '1b', '1c', '1d', '1e', '1f',
    # '20', '21', '22', '23', '24', '25', '26', '27', '28', '29', '2a', '2b', '2c', '2d', '2e', '2f',
    # '30', '31', '32', '33', '34', '35', '36', '37', '38', '39', '3a', '3b', '3c', '3d', '3e', '3f',
    # '40', '41', '42', '43', '44', '45', '46', '47', '48', '49', '4a', '4b', '4c', '4d', '4e', '4f',
    # '50', '51', '52', '53', '54', '55', '56', '57', '58', '59', '5a', '5b', '5c', '5d', '5e', '5f',
    # '60', '61', '62', '63', '64', '65', '66', '67', '68', '69', '6a', '6b', '6c', '6d', '6e', '6f',
    # '70', '71', '72', '73', '74', '75', '76', '77', '78', '79', '7a', '7b', '7c', '7d', '7e', '7f',
    # '80', '81', '82', '83', '84', '85', '86', '87', '88', '89', '8a', '8b', '8c', '8d', '8e', '8f',
    # '90', '91', '92', '93', '94', '95', '96', '97', '98', '99', '9a', '9b', '9c', '9d', '9e', '9f',
    # 'a0', 'a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a7', 'a8', 'a9', 'aa', 'ab', 'ac', 'ad', 'ae', 'af',
    # 'b0', 'b1', 'b2', 'b3', 'b4', 'b5', 'b6', 'b7', 'b8', 'b9', 'ba', 'bb', 'bc', 'bd', 'be', 'bf',
    # 'c0', 'c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7', 'c8', 'c9', 'ca', 'cb', 'cc', 'cd', 'ce', 'cf',
    # 'd0', 'd1', 'd2', 'd3', 'd4', 'd5', 'd6', 'd7', 'd8', 'd9', 'da', 'db', 'dc', 'dd', 'de', 'df',
    # 'e0', 'e1', 'e2', 'e3', 'e4', 'e5', 'e6', 'e7', 'e8', 'e9', 'ea', 'eb', 'ec', 'ed', 'ee', 'ef',
    # 'f0', 'f1', 'f2', 'f3', 'f4', 'f5', 'f6', 'f7', 'f8', 'f9', 'fa', 'fb', 'fc', 'fd', 'fe', 'ff',
    global buffer
    first_level = get_unprocessed_tar(file_path)
    while first_level is not None:
        failed = False
        for i in range(FETCH_PASS):
            try:
                ftp_mirror(file_path, first_level)
                print(f'✅ Fetched {first_level} @ {i} pass')
            except Exception as e:
                print(f'❌ Failed to fetch {first_level} @ {i} pass: {e}')
                failed = True
                break
            try:
                s5_sync(file_path, first_level)
                print(f'✅ Synced {first_level} @ {i} pass')
            except Exception as e:
                print(f'❌ Failed to sync {first_level} @ {i} pass: {e}')
                failed = True
                break
        if failed:
            print(f'❌ Failed to fetch/sync {first_level}')
            first_level = get_unprocessed_tar(file_path)
            continue
        tar_files = find_tar_files(os.path.join(file_path, first_level))
        for tar_file in tar_files:
            rel_path = os.path.relpath(tar_file, file_path)
            m = re.search(r'PMC(\d+)\.tar\.gz$', tar_file)
            if m:
                pmc_id = m.group(1)
                s3_key = get_address_by_key(SUB_DIR_TAR, rel_path)
                s3_url = get_url_by_key(s3_key)
                print(f'🌟 Found {pmc_id} => {s3_url}')
                buffer.append([
                    s3_key,
                    f'[{{"Value": "PMC{pmc_id}", "IdType": "pmc"}}]',
                ])
                if not check_buffer_tar(force=False):
                    failed = True
        if not check_buffer_tar(force=True):
            failed = True
        if failed:
            print(f'❌ Failed to insert {first_level}')
            first_level = get_unprocessed_tar(file_path)
            continue
        print(f'✅ Inserted {first_level}')
        try:
            local_path = os.path.join(file_path, first_level)
            shutil.rmtree(local_path)
            print(f'🗑️ Deleted {local_path}')
        except Exception as e:
            print(f'⚠️ Failed to delete {local_path}: {e}')
        first_level = get_unprocessed_tar(file_path)

def generate_hex_sub_task():
    hex_codes = []
    for i in range(256):
        hex_code = format(i, '02x')
        hex_codes.append(f"'{hex_code}'")
    return hex_codes

def ftp_mirror(file_path, sub_dir):
    cpus = os.cpu_count() - 2
    if cpus < 2:
        cpus = 2
    run(f'lftp -e "mirror --continue --only-newer --no-perms --use-cache --parallel={cpus} --verbose /pub/pmc/oa_package/{sub_dir} {file_path}/{sub_dir}; quit" ftp.ncbi.nlm.nih.gov', live=True)

def s5_sync(file_path, sub_dir):
    s3_endpoint = f' --endpoint-url {S3_ENDPOINT}' if S3_ENDPOINT else ''
    path = os.path.join(file_path, sub_dir)
    run(f's5cmd {s3_endpoint} sync {path}/ s3://medpub/{SUB_DIR_TAR}/{sub_dir}/', live=True)

__all__ = [
    'fetch_txt',
    'fetch_pdf',
    'fetch_tar'
]
