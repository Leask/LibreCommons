from lib.dataset import init
from lib.s3 import exists
from lib.utilitas import read_json
import concurrent.futures
import os


DATASET = 'pd12m'
META_PATH = '/Volumes/Betty/Datasets/download/pd12m_v3'
IDF = True
MAX_WORKERS = 100000
# DATASET = 'cc12m'
# META_PATH = '/Volumes/Ann/Datasets/download/cc12m_jpg'
# DATASET = 'cc12m_woman'
# META_PATH = '/Volumes/Ann/Datasets/download/cc12m_woman_jpg'

ds = init(DATASET, i2d=IDF)
i = 0
last_folder = 0
# last_item = 1000000


def process_meta_file(meta_folder, meta_file):
    global i
    meta_path = os.path.join(meta_folder, meta_file)
    print(f"✨ Processing meta {i}: {meta_path}")
    meta = read_json(meta_path)
    if meta['status'] != 'success' or meta['error_message'] is not None:
        print(
            f"❌ Fetch error {meta_file}: {meta['error_message'] or 'Unknown error'}"
        )
    meta = ds.map_meta(meta)
    try:
        meta_snapshot = meta_file
        if ds.exists(meta):
            return print(
                f'😄 Existing in database: {meta_snapshot}, skipping.'
            )
        # @todo: Disable this section can speed up the process,
        # but it will not check if the file is ready or not. {
        if not exists(meta['origin_storage_id']):
            print(f"❌ Not ready: {meta_file}, skipping.")
            return
        # }
        ds.insert(meta)
        print(f'🔥 Inserted meta: {meta_snapshot}')
    except Exception as e:
        print(f"❌ Error processing: {str(e)}")


def run_host():
    global i
    for sub_folder in sorted([
        dir for dir in os.listdir(META_PATH) if
        dir.find('.') == -1 and int(dir) >= last_folder
    ]):
        meta_folder = os.path.join(META_PATH, sub_folder)
        if not os.path.isdir(meta_folder):
            continue
        meta_files = sorted([
            name for name in os.listdir(meta_folder) if name.endswith('.json')
        ])
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = []
            for meta_file in meta_files:
                i += 1
                # if i <= last_item:
                #     print(f'Catching up: {i}')
                #     continue
                futures.append(executor.submit(
                    process_meta_file, meta_folder, meta_file
                ))
                for future in concurrent.futures.as_completed(futures):
                    futures.remove(future)
    print('Done!')


__all__ = [
    'run_host'
]
