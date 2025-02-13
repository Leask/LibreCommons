from lib.caption import caption_image, img_collate
from lib.dataset import init
from lib.hatchet import SCHEDULE_TIMEOUT, STEP_RETRIES, STEP_TIMEOUT, concurrency, hatchet, logs
from lib.s3 import get_url_by_key
import os
import socket
import uuid

WORKFLOW = 'Caption'
WORKER = 'Caption'
WORKFLOW_LIMIT = int(os.environ.get('WORKFLOW_LIMIT_CAPTION', '30'))
WORKER_LIMIT = int(os.environ.get('WORKER_LIMIT_CAPTION', '1'))

hostname = socket.gethostname()
if hostname == 'lambda2':
    print(f'Use GPU 1 only...')
    os.environ['CUDA_VISIBLE_DEVICES'] = '1'


@hatchet.workflow(
    name=WORKFLOW, schedule_timeout=SCHEDULE_TIMEOUT,
    on_events=['dataset:caption'], concurrency=concurrency(WORKFLOW_LIMIT)
)
class CaptionWorkflow:
    @hatchet.step(timeout=STEP_TIMEOUT, retries=STEP_RETRIES)
    def prepare_data(self, context):
        task_id = uuid.uuid4()

        def log(msg, task_id=task_id):
            return logs(context, msg, task_id)

        log(f'✨ ({task_id}) Preparing data...')
        args = context.workflow_input()
        meta_items = args['meta_items'] if type(args['meta_items']) == list else [
            args['meta_items']]
        urls = {meta['id']: get_url_by_key(
            meta['processed_storage_id']) for meta in meta_items}
        context.set('task_id', task_id)
        context.set('dataset', args['dataset'])
        context.set('meta_items', meta_items)
        context.set('urls', urls)
        context.set('images', img_collate(meta_items))
        log(f'👌 ({task_id}) Data preparation done.')
        return context

    @hatchet.step(timeout=STEP_TIMEOUT, retries=STEP_RETRIES)
    def caption(self, context):

        def log(msg, task_id=context.get('task_id')):
            return logs(context, msg, task_id)

        log(f'✨ ({context.get('task_id')}) Caption images...')
        cap_res = caption_image(context.get('images', preloaded=True))
        context.delete('images')
        context.set('captions', cap_res)
        log(f'👌 ({context.get("task_id")}) Image captioning done.')
        return context

    @hatchet.step(timeout=STEP_TIMEOUT, retries=STEP_RETRIES)
    def update_db(self, context):

        def log(msg, task_id=context.get('task_id')):
            return logs(context, msg, task_id)

        try:
            ds = init(context.get('dataset'))
        except Exception as e:
            log(f"❌ Unable to init dataset: {context.get('dataset')}. Error: {e}")
            return {'dataset': context.get('dataset'), 'meta_items': []}

        captions = context.get('captions')
        context.delete('captions')
        if captions is not None:
            for i in captions:
                if context.done():
                    log(f"❌ Job canceled: {context.get('dataset')}.")
                    return {'dataset': context.get('dataset'), 'captions': {}}
                snapshot = f'[{i}] {context.get('urls')[i]}'
                try:
                    ds.update_by_id(i, {
                        'caption_qw25vl': snapshot[i]['caption'],
                        'caption_long_qw25vl': snapshot[i]['caption_long']
                    })
                    log(f'🔥 ({snapshot}) Updated caption: ' +
                        snapshot[i]['caption'])
                except Exception as e:
                    log(f'❌ ({snapshot}) Error updating caption: {e}')
                    print(snapshot)
        else:
            log('❌ No caption result.')
        log('👌 Done!')
        return {'dataset': context.get('dataset'), 'captions': snapshot}


def run_worker():
    worker = hatchet.worker(WORKER, max_runs=WORKER_LIMIT)
    worker.register_workflow(CaptionWorkflow())
    worker.start()
