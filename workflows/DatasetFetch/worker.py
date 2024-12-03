from ext import get_ext
from lib.hatchet import hatchet
from lib.s_three import upload_file
from lib.utilitas import download, json_dumps, sha256
import os
import tempfile

ACCEPTED_DATASETS = ['vintage-450k']


def check_dataset(dataset):
    if dataset not in ACCEPTED_DATASETS:
        print(f'Invalid dataset: {dataset}')
        return False
    return True


@hatchet.workflow(name='DatasetFetch', schedule_timeout='30m', on_events=['dataset:fetch'])
class DatasetFetchWorkflow:
    @hatchet.step(timeout='10m')  # retries=3
    def download_data(self, context):
        # https://docs.hatchet.run/home/features/timeouts
        # context.refresh_timeout("15s")
        args = context.workflow_input()
        if not check_dataset(args['dataset']):
            return {'dataset': args['dataset'], 'meta_items': []}
        ext = get_ext(args['dataset'])
        meta_items = args['meta_items'] if type(args['meta_items']) == list \
            else [args['meta_items']]
        task_hash = sha256(json_dumps(meta_items))
        temp_path = tempfile.TemporaryDirectory(suffix=f'-{task_hash}')
        results = []
        for meta_item in meta_items:
            row_snapshot = meta_item.get('url') \
                or meta_item.get('image_url') \
                or f'{json_dumps(meta_item)[:100]}...'
            print(f"✨ Processing url: {row_snapshot}")
            res_mm = ext.map_meta(meta_item)
            s3_key, meta = res_mm['s3_key'], res_mm['meta']
            filename = os.path.join(temp_path.name, f"{meta['hash']}.jpg")
            try:
                download(meta['url'], filename)
                print(f"Downloaded {meta['url']} to: {filename}")
                meta['origin_storage_id'] = upload_file(filename, s3_key)
                print(f"Uploaded to S3: {meta['origin_storage_id']}")
                results.append(meta)
            except Exception as e:
                print(f"Error handling {row_snapshot}: {e}")
        return {
            'dataset': args['dataset'],
            'meta_items': results,
        }

    @hatchet.step(parents=['download_data'], timeout='10m')
    def process_data(self, context):
        args = context.step_output(step='download_data')
        if not check_dataset(args['dataset']):
            return {'dataset': args['dataset'], 'meta_items': []}
        print(f"🔥 Batch inserting {len(args['meta_items'])} "
              + "meta into database...")
        ext = get_ext(args['dataset'])
        try:
            ext.insert(args['meta_items'])
            print('👌 Done!')
        except Exception as e:
            print(f'Error handling meta: {e}')
        return {
            'dataset': args['dataset'],
            'meta_items': args['meta_items'],
        }


def run_worker():
    worker = hatchet.worker('DatasetFetch')
    worker.register_workflow(DatasetFetchWorkflow())
    worker.start()
