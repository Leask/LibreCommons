from dataset import get_ext
from lib.embedding import encode
from lib.hatchet import ConcurrencyExpression, ConcurrencyLimitStrategy, hatchet, logs
from lib.preprocess import process
from lib.s_three import download_file, upload_file
from lib.utilitas import json_dumps, sha256
from lib.utilitas import write_image
import os
import tempfile
import uuid

ACCEPTED_DATASETS = ['vintage-450k']
WORKFLOW = 'Embedding'
WORKER = 'Embedding'

# https://docs.hatchet.run/home/features/timeouts
SCHEDULE_TIMEOUT = f'{365 * 24}h'
STEP_TIMEOUT = '5m'
STEP_RETRIES = 3

# https://docs.hatchet.run/home/features/concurrency/round-robin
LIMIT_EXPRESSION = 'input.dataset'
LIMIT_STRATEGY = ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN
WORKFLOW_LIMIT = 2
WORKER_LIMIT = 2


def check_dataset(dataset):
    if dataset not in ACCEPTED_DATASETS:
        print(f'Invalid dataset: {dataset}')
        return False
    return True


@hatchet.workflow(
    name=WORKFLOW, schedule_timeout=SCHEDULE_TIMEOUT,
    on_events=['dataset:embedding'], concurrency=ConcurrencyExpression(
        expression=LIMIT_EXPRESSION, limit_strategy=LIMIT_STRATEGY,
        max_runs=WORKFLOW_LIMIT,
    )
)
class EmbeddingWorkflow:
    @hatchet.step(timeout=STEP_TIMEOUT, retries=STEP_RETRIES)
    def embedding(self, context):

        task_id = uuid.uuid4()

        def log(msg, task_id=task_id):
            return logs(context, msg, task_id)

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
        images = []
        for meta in meta_items:
            meta_snapshot = meta.get('origin_storage_id') \
                or meta.get('id') \
                or f'{json_dumps(meta)[:100]}...'
            log(f"✨ Processing image: {meta_snapshot}")
            filename = os.path.join(temp_path.name, f"{meta['hash']}.jpg")
            try:
                download_file(meta['origin_storage_id'], filename)
                log(f"Downloaded {meta['origin_storage_id']} to: {filename}")
                ps_result = process(filename)
                if ps_result is None:
                    raise Exception(f'❌ Error processing: {meta_snapshot}')
                if ps_result['processed']:
                    sub_name = f"{meta['hash']}_processed.jpg"
                    filename = os.path.join(temp_path.name, sub_name)
                    s3_key = os.path.join(args['dataset'], sub_name)
                    write_image(ps_result['processed_image'], filename)
                    upload_file(filename, s3_key)
                    log(f"Uploaded processed image to S3: {s3_key}")
                if not os.path.exists(filename):
                    raise Exception(f'❌ Error processing: {meta_snapshot}')
                meta.update(ps_result['meta'])
                images.append({
                    'image': ps_result['processed_image'], 'meta': meta,
                })
            except Exception as e:
                log(f"❌ Error handling {meta_snapshot}: {e}")
                continue
        meta_items = []
        try:
            log('Embedding images...')
            end_res = encode([img['image'] for img in images])
            for i, img in enumerate(images):
                img['meta']['vector'] = end_res[i].tolist()
                meta_items.append(img['meta'])
            ext.upsert(meta_items)
            log(f'🔥 Upserted {len(meta_items)} meta.')
        except Exception as e:
            log(f"❌ Error handling {meta_snapshot}: {e}")
        log('👌 Done!')
        return {
            'dataset': args['dataset'],
            'meta_items': meta_items,
        }


def run_worker():
    worker = hatchet.worker(WORKER, max_runs=WORKER_LIMIT)
    worker.register_workflow(EmbeddingWorkflow())
    worker.start()
