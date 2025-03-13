from lib.dataset import init
from lib.hatchet import SCHEDULE_TIMEOUT, STEP_RETRIES, STEP_TIMEOUT, concurrency, hatchet, logs
from lib.s3 import exists, get_address_by_key, upload_file
from lib.utilitas import download, json_dumps, sha256, get_file_type
import os
import tempfile
import time
import uuid

WORKFLOW = 'DatasetFetch'
WORKER = 'DatasetFetch'
WORKFLOW_LIMIT = int(os.environ.get('WORKFLOW_LIMIT_DATASETFETCH', '500'))
WORKER_LIMIT = int(os.environ.get('WORKER_LIMIT_DATASETFETCH', '1'))
# i = 0


@hatchet.workflow(
    name=WORKFLOW, schedule_timeout=SCHEDULE_TIMEOUT,
    on_events=['dataset:fetch'], concurrency=concurrency(WORKFLOW_LIMIT)
)
class DatasetFetchWorkflow:
    @hatchet.step(timeout=STEP_TIMEOUT, retries=STEP_RETRIES)
    def download_data(self, context):
        global i
        task_id = uuid.uuid4()

        def log(msg, task_id=task_id):
            return logs(context, msg, task_id)

        def sleep(seconds=1):
            log(f'⏰ Sleeping for {seconds} second to avoid rate limit...')
            time.sleep(seconds)

        # https://docs.hatchet.run/home/features/timeouts
        # context.refresh_timeout("15s")
        args = context.workflow_input()
        try:
            ds = init(args['dataset'])
        except Exception as e:
            log(f"❌ Unable to init dataset: {args['dataset']}. Error: {e}")
            return {'dataset': args['dataset'], 'meta_items': []}
        meta_items = args['meta_items'] if type(args['meta_items']) == list \
            else [args['meta_items']]
        task_hash = sha256(json_dumps(meta_items))
        temp_path = tempfile.TemporaryDirectory(suffix=f'-{task_hash}')
        results = []
        for meta in meta_items:
            # i += 1
            # if i %  == 0:
            sleep(3)
            snapshot = ds.snapshot(meta)
            log(f'✨ Processing item: {snapshot}')
            s3_key = ds.get_s3_key(meta)
            subfix = 'jpg'
            match args['dataset']:
                case 'arxiv':
                    subfix = 'pdf'
            filename = os.path.join(temp_path.name, f"{meta['hash']}.{subfix}")
            try:
                s3_exs = exists(s3_key)
                if s3_exs:
                    meta['origin_storage_id'] = get_address_by_key(s3_key)
                    log(f"Skipping download: {meta['origin_storage_id']}")
                else:
                    download(meta['url'], filename)
                    log(f"Downloaded {meta['url']} to: {filename}")
                    if get_file_type(filename) != 'PDF':
                        raise ValueError('Unexpected file type.')
                    meta['origin_storage_id'] = upload_file(filename, s3_key)
                    log(f"Uploaded to S3: {meta['origin_storage_id']}")
                ds.insert(meta)
                log(f'🔥 Inserted meta: {snapshot}')
            except Exception as e:
                log(f'❌ Error handling {snapshot}: {e}')
                continue
            results.append(meta)
        log('👌 Done!')
        return {
            'dataset': args['dataset'],
            'meta_items': results,
        }


def run_worker():
    worker = hatchet.worker(WORKER, max_runs=WORKER_LIMIT)
    worker.register_workflow(DatasetFetchWorkflow())
    worker.start()
