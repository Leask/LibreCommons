from .medpub import fetch_txt, fetch_pdf, fetch_tar
from lib.config import GlobalConfig
from lib.coordination import heartbeat
from lib.dataset import init
from lib.gcs import download_file
from lib.s3 import exists, get_address_by_key, upload_file
from lib.utilitas import download, json_dumps, sha256, get_file_type
import os
import sys
import tempfile
import time

WORKER = 'fetch'
BATCH_SIZE = 100
ERR_NO_CANDIDATE = 'No valid PDF candidate.'
dataset_name = None
ds = None
buffer = []


def get_unprocessed(name):
    worker_count, worker_order, _ = heartbeat(f'{WORKER}-{name}')
    # worker_count, worker_order, _ = 1, 0, False
    where_conditions = ['origin_storage_id is NULL'] # 'id > 3678444'
    params = []
    if worker_count > 1:
        where_conditions.append('id %% %s = %s')
        params.extend([worker_count, worker_order])
    resp = ds.query(f'SELECT * FROM {ds.get_table_name()}'
                 + ' WHERE ' + ' AND '.join(where_conditions)
                 + ' ORDER BY id ASC LIMIT %s',
                 tuple(params + [BATCH_SIZE]))
    res = []
    for item in resp:
        nItem = item.copy()
        for field in item.keys():
            if field.startswith('vector'):
                nItem.pop(field, None)
        res.append(nItem)
    return res


def trigger(force=False):
    global buffer
    if force or len(buffer) >= BATCH_SIZE:
        if GlobalConfig.DRYRUN:
            print(f"Dryrun: {buffer}")
        else:
            download_data({'meta_items': buffer})
        buffer = []


def sleep(seconds=1):
    print(f'⏰ Sleeping for {seconds} second(s) to avoid rate limit...')
    time.sleep(seconds)


def download_data(args) -> dict:
    meta_items = args['meta_items'] if type(args['meta_items']) == list \
        else [args['meta_items']]
    task_hash = sha256(json_dumps(meta_items))
    temp_path = tempfile.TemporaryDirectory(suffix=f'-{task_hash}')
    results = []
    for meta in meta_items:
        snapshot = ds.snapshot(meta)
        print(f'✨ Processing item: {snapshot}')
        s3_key = ds.get_s3_key(meta)
        match dataset_name:
            case 'arxiv':
                subfix = 'pdf'
            case _:
                subfix = 'jpg'
        filename = os.path.join(temp_path.name, f"{sha256(meta['url'])}.{subfix}")
        try:
            match dataset_name:
                case 'arxiv':
                    os.environ['GCS_BUCKET'] = "arxiv-dataset"
                    arr_pid = meta['paper_id'].split('/')
                    meta['origin_storage_id'] = ''
                    v = []
                    for x in meta['versions']:
                        v.insert(0, x['version'] if x.__class__.__name__ == 'dict' and x.get('version') else x)
                    for x in v:
                        if len(arr_pid) == 1:
                            gcs_url = f"gs://arxiv-dataset/arxiv/arxiv/pdf/{meta['paper_id'].split('.')[0]}/{meta['paper_id']}{x}.pdf"
                        elif len(arr_pid) == 2:
                            gcs_url = f"gs://arxiv-dataset/arxiv/{arr_pid[0]}/pdf/{arr_pid[1][:4]}/{arr_pid[1]}{x}.pdf"
                        else:
                            raise ValueError('Invalid paper_id.')
                        try:
                            download_file(gcs_url, filename)
                            assert get_file_type(filename) == 'PDF', 'Unexpected file type.'
                            print(f'✅ Success: {gcs_url} => {filename}')
                            break
                        except Exception as e:
                            if '404' in str(e):
                                e = '404 Not Found'
                            print(f"⚠️  Failed: {gcs_url} => {e}")
                    if get_file_type(filename) != 'PDF':
                        for x in v:
                            url = f"{meta['url']}{x}"
                            try:
                                sleep(1)
                                download(url, filename)
                                assert get_file_type(filename) == 'PDF', 'Unexpected file type.'
                                print(f'✅ Success: {url} => {filename}')
                                break
                            except Exception as e:
                                if '404' in str(e):
                                    e = '404 Not Found'
                                print(f"⚠️  Failed: {url} => {e}")
                    assert get_file_type(filename) == 'PDF', ERR_NO_CANDIDATE
                    meta['origin_storage_id'] = upload_file(filename, s3_key)
                    print(f"✅ Uploaded to S3: {meta['origin_storage_id']}")
                case _:
                    sleep(1)
                    download(meta['url'], filename)
                    print(f"✅ Downloaded {meta['url']} to: {filename}")
                    meta['origin_storage_id'] = upload_file(filename, s3_key)
                    print(f"✅ Uploaded to S3: {meta['origin_storage_id']}")
        except Exception as e:
            print(f'❌ Error handling {snapshot}: {e}')
            if str(e) != ERR_NO_CANDIDATE:
                print(meta)
                sys.exit(1)
        ds.update_by_id(meta['id'], {
            'origin_storage_id': meta['origin_storage_id'],
        })
        print(f'🔥 Inserted meta: {snapshot}')
        results.append(meta)
    print('👌 Done!')
    return {'meta_items': results}


def run(name, file_path, source = None):
    global buffer, dataset_name, ds
    limit, i = 0, 0
    dataset_name = name
    try:
        ds = init(dataset_name)
    except Exception as e:
        print(f"❌ Unable to init src-dataset: {dataset_name}. Error: {e}")
        sys.exit(1)
    match name:
        case 'medpub':
            assert file_path is not None, "Raw data path is required"
            match source:
                case 'txt_comm':
                    return fetch_txt(ds, file_path, 'comm')
                case 'txt_noncomm':
                    return fetch_txt(ds, file_path, 'noncomm')
                case 'txt_timebound':
                    return fetch_txt(ds, file_path, 'timebound')
                case 'txt_manuscript':
                    return fetch_txt(ds, file_path, 'manuscript')
                case 'pdf':
                    return fetch_pdf(ds, file_path)
                case 'tar':
                    return fetch_tar(ds, file_path)
                case _:
                    raise ValueError(f'Unsupported source: {source}')
    meta_items = get_unprocessed(name)
    while len(meta_items) > 0:
        should_break = False
        for meta in meta_items:
            i += 1
            meta_snapshot = ds.snapshot(meta)
            print(f"Processing row {i} - {meta['id']}: {meta_snapshot}")
            # print(meta)
            buffer.append(meta)
            trigger()
            if i >= limit > 0:
                should_break = True
                break
        if should_break:
            break
        meta_items = get_unprocessed(name)
    trigger(force=True)
    print('All Done!')


__all__ = [
    'run'
]
