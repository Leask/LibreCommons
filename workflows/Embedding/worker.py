from dataset import get_dataset
from lib.embedding import encode
from lib.hatchet import SCHEDULE_TIMEOUT, STEP_RETRIES, STEP_TIMEOUT, concurrency, hatchet, logs
from lib.preprocess import process
from lib.s_three import download_file, upload_file
from lib.utilitas import json_dumps, sha256
from lib.utilitas import write_image
import os
import tempfile
import uuid

WORKFLOW = 'Embedding'
WORKER = 'Embedding'
RUN_LIMIT = 2


@hatchet.workflow(
    name=WORKFLOW, schedule_timeout=SCHEDULE_TIMEOUT,
    on_events=['dataset:embedding'], concurrency=concurrency(RUN_LIMIT)
)
class EmbeddingWorkflow:
    @hatchet.step(timeout=STEP_TIMEOUT, retries=STEP_RETRIES)
    def embedding(self, context):

        task_id = uuid.uuid4()

        def log(msg, task_id=task_id):
            return logs(context, msg, task_id)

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
        images = []
        for meta in meta_items:
            snapshot = ds.snapshot(meta)
            log(f'✨ Processing item: {snapshot}')
            s3_address = meta['origin_storage_id']
            filename = os.path.join(temp_path.name, f"{meta['hash']}.jpg")
            try:
                download_file(s3_address, filename)
                log(f'Downloaded {s3_address} to: {filename}')
                ps_result = process(filename)
                if ps_result is None:
                    raise Exception(f'❌ Error processing: {snapshot}')
                if ps_result['processed']:
                    sub_name = f"{meta['hash']}_processed.jpg"
                    filename = os.path.join(temp_path.name, sub_name)
                    s3_key = os.path.join(args['dataset'], sub_name)
                    write_image(ps_result['processed_image'], filename)
                    s3_address = upload_file(filename, s3_key)
                    log(f"Uploaded processed image to S3: {s3_key}")
                if not os.path.exists(filename) and not s3_address:
                    raise Exception(f'❌ Error processing: {snapshot}')
                id = ps_result['meta']['id']
                meta = ps_result['meta']
                meta['processed_storage_id'] = s3_address
                del meta['id']
                images.append({
                    'image': ps_result['processed_image'],
                    'id': id, 'meta': meta,
                })
            except Exception as e:
                log(f'❌ Error handling {snapshot}: {e}')
                continue
        meta_items = []
        try:
            log('Embedding images...')
            end_res = encode([img['image'] for img in images])
            for i, img in enumerate(images):
                img['meta']['vector'] = end_res[i].tolist()
                ds.update_by_id(img['id'], img['meta'])
                log(f'🔥 Updated meta: {snapshot}')
                del img['meta']['vector']
                meta_items.append({'id': img['id'], **img['meta']})
        except Exception as e:
            log(f'❌ Error handling {snapshot}: {e}')
        log('👌 Done!')
        return {
            'dataset': args['dataset'],
            'meta_items': meta_items,
        }


def run_worker():
    worker = hatchet.worker(WORKER, max_runs=RUN_LIMIT)
    worker.register_workflow(EmbeddingWorkflow())
    worker.start()
