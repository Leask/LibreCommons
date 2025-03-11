from lib.dataset import init
from lib.embedding import encode_image
from lib.hatchet import SCHEDULE_TIMEOUT, STEP_RETRIES, STEP_TIMEOUT, concurrency, hatchet, logs
from lib.preprocess import process
from lib.s3 import download_file, upload_file
from lib.utilitas import json_dumps, sha256
from lib.utilitas import write_image
import os
import socket
import tempfile
import uuid

WORKFLOW = 'Embedding_Image'
WORKER = 'Embedding_Image'
WORKFLOW_LIMIT = int(os.environ.get('WORKFLOW_LIMIT_EMBEDDING', '500'))
WORKER_LIMIT = int(os.environ.get('WORKER_LIMIT_EMBEDDING', '10'))

hostname = socket.gethostname()
if hostname == 'lambda2':
    print(f'Use GPU 1 only...')
    os.environ["CUDA_VISIBLE_DEVICES"] = "1"


@hatchet.workflow(
    name=WORKFLOW, schedule_timeout=SCHEDULE_TIMEOUT,
    on_events=['dataset:embedding_image'], concurrency=concurrency(WORKFLOW_LIMIT)
)
class EmbeddingWorkflow:
    @hatchet.step(timeout=STEP_TIMEOUT, retries=STEP_RETRIES)
    def embedding(self, context):

        task_id = uuid.uuid4()

        def log(msg, task_id=task_id):
            return logs(context, msg, task_id)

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
        images = []
        for meta in meta_items:
            if context.done():
                log(f"❌ Job canceled: {args['dataset']}.")
                return {'dataset': args['dataset'], 'meta_items': []}
            snapshot = ds.snapshot(meta)
            log(f'✨ Processing item: {snapshot}')
            s3_address = meta['processed_storage_id'] if args['dataset'] == 'alpha' else meta['origin_storage_id']
            filename = os.path.join(temp_path.name, f"{meta['hash']}.jpg")
            try:
                download_file(s3_address, filename)
                log(f'Downloaded {s3_address} to: {filename}')
                ps_result = process(filename)
                id = meta['id']
                if args['dataset'] == 'alpha':
                    meta['processed_storage_id'] = s3_address
                elif args['dataset'] != 'alpha' and ps_result['processed']: # alpha does not need processed image
                    subfix = '.processed.jpg'
                    sub_name = f"{meta['hash']}{subfix}"
                    filename = os.path.join(temp_path.name, sub_name)
                    write_image(ps_result['processed_image'], filename)
                    s3_key = f'{s3_address}{subfix}'
                    s3_address = upload_file(filename, s3_key)
                    log(f"Uploaded processed image to S3: {s3_address}")
                    meta = ps_result['meta']
                    meta['processed_storage_id'] = s3_address
                else:
                    meta = {}
                if not os.path.exists(filename) and not s3_address:
                    raise Exception(f'Download / upload failed.')
                images.append({
                    'image': ps_result['processed_image'],
                    'id': id, 'meta': meta,
                })
            except Exception as e:
                log(f'❌ ({snapshot}) {e}')
                continue
        meta_items, end_res = [], None
        try:
            log('Embedding images...')
            snapshot = json_dumps([img['id'] for img in images])
            end_res = encode_image([img['image'] for img in images])
        except Exception as e:
            log(f'❌ ({snapshot}) Error embedding: {e}')
        if end_res is not None:
            for i, img in enumerate(images):
                if context.done():
                    log(f"❌ Job canceled: {args['dataset']}.")
                    return {'dataset': args['dataset'], 'meta_items': []}
                snapshot = img['meta']['processed_storage_id']
                img['meta']['vector_siglip'] = end_res[i].tolist()
                try:
                    if args['dataset'] == 'alpha':
                        del img['meta']['hash']
                        del img['meta']['origin_storage_id']
                        del img['meta']['processed_storage_id']
                    # print(img['id'], img['meta'])
                    ds.update_by_id(img['id'], img['meta'])
                    log(f'🔥 ({snapshot}) Updated meta.')
                    del img['meta']['vector_siglip']
                    meta_items.append({'id': img['id'], **img['meta']})
                except Exception as e:
                    log(f'❌ ({snapshot}) Error updating meta: {e}')
                    print(img['meta'])
        else:
            log('❌ No embedding result.')
        log('👌 Done!')
        return {
            'dataset': args['dataset'],
            'meta_items': meta_items,
        }


def run_worker():
    worker = hatchet.worker(WORKER, max_runs=WORKER_LIMIT)
    worker.register_workflow(EmbeddingWorkflow())
    worker.start()
