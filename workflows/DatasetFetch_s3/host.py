from dataset import get_dataset
from lib.s_three import exists
from lib.utilitas import read_json
import concurrent.futures
import os


# Done!

# Processing!
DATASET = 'cc12m_cleaned'
META_PATH = '/Volumes/Ann/Datasets/download/cc12m_cleaned_v3'
IDF = True
MAX_WORKERS = 30
# DATASET = 'cc12m'
# META_PATH = '/Volumes/Ann/Datasets/download/cc12m_jpg'
# DATASET = 'cc12m_woman'
# META_PATH = '/Volumes/Ann/Datasets/download/cc12m_woman_jpg'

ds = get_dataset(DATASET, i2d=IDF)
i = 0


def process_meta_file(meta_folder, meta_file):
    global i
    if not meta_file.endswith('.json'):
        return
    i += 1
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
        # @todo: Temporary Disabled for speed
        # if not exists(meta['origin_storage_id']):
        #     print(f"❌ Not ready: {meta_file}, skipping.")
        #     continue
        ds.insert(meta)
        print(f'🔥 Inserted meta: {meta_snapshot}')
    except Exception as e:
        print(f"❌ Error processing: {str(e)}")


def run_host():
    global i
    for sub_folder in sorted(os.listdir(META_PATH)):
        meta_folder = os.path.join(META_PATH, sub_folder)
        if not os.path.isdir(meta_folder):
            continue
        meta_files = sorted(os.listdir(meta_folder)):
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = [executor.submit(
                process_meta_file, meta_folder, meta_file
            ) for meta_file in meta_files]
            concurrent.futures.wait(futures)
    print('Done!')


__all__ = [
    'run_host'
]
