from dataset import get_dataset
from lib.hatchet import ConcurrencyExpression, ConcurrencyLimitStrategy, hatchet, logs
from lib.s_three import exists, get_address_by_key, upload_file
from lib.utilitas import download, json_dumps, sha256
import os
import tempfile
import uuid

WORKFLOW = 'DatasetFetch'
WORKER = 'DatasetFetch'

# https://docs.hatchet.run/home/features/timeouts
SCHEDULE_TIMEOUT = f'{365 * 24}h'
STEP_TIMEOUT = '3m'
STEP_RETRIES = 3

# https://docs.hatchet.run/home/features/concurrency/round-robin
LIMIT_EXPRESSION = 'input.dataset'
LIMIT_STRATEGY = ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN
RUN_LIMIT = 100


@hatchet.workflow(
    name=WORKFLOW, schedule_timeout=SCHEDULE_TIMEOUT,
    on_events=['dataset:fetch'], concurrency=ConcurrencyExpression(
        expression=LIMIT_EXPRESSION, limit_strategy=LIMIT_STRATEGY,
        max_runs=RUN_LIMIT,
    )
)
class DatasetFetchWorkflow:
    @hatchet.step(timeout=STEP_TIMEOUT, retries=STEP_RETRIES)
    def download_data(self, context):

        task_id = uuid.uuid4()

        def log(msg, task_id=task_id):
            return logs(context, msg, task_id)

        # https://docs.hatchet.run/home/features/timeouts
        # context.refresh_timeout("15s")
        args = context.workflow_input()
        try:
            ds = get_dataset(args['dataset'])
        except Exception as e:
            log(f"❌ Unsupported dataset: {args['dataset']}. Error: {e}")
            return {'dataset': args['dataset'], 'meta_items': []}
        meta_items = args['meta_items'] if type(args['meta_items']) == list \
            else [args['meta_items']]
        task_hash = sha256(json_dumps(meta_items))
        temp_path = tempfile.TemporaryDirectory(suffix=f'-{task_hash}')
        results = []
        for meta in meta_items:
            row_snapshot = ds.snapshot(meta)
            log(f"✨ Processing url: {row_snapshot}")
            s3_key = ds.get_s3_key(meta)
            filename = os.path.join(temp_path.name, f"{meta['hash']}.jpg")
            try:
                s3_exs = exists(s3_key)
                if s3_exs:
                    meta['origin_storage_id'] = get_address_by_key(s3_key)
                    log(f"Skipping download: {meta['origin_storage_id']}")
                else:
                    download(meta['url'], filename)
                    log(f"Downloaded {meta['url']} to: {filename}")
                    meta['origin_storage_id'] = upload_file(filename, s3_key)
                    log(f"Uploaded to S3: {meta['origin_storage_id']}")
                ds.insert(meta)
                log(f"🔥 Inserted meta: {row_snapshot}")
            except Exception as e:
                log(f"❌ Error handling {row_snapshot}: {e}")
                continue
            results.append(meta)
        log('👌 Done!')
        return {
            'dataset': args['dataset'],
            'meta_items': results,
        }


def run_worker():
    worker = hatchet.worker(WORKER, max_runs=RUN_LIMIT)
    worker.register_workflow(DatasetFetchWorkflow())
    worker.start()
