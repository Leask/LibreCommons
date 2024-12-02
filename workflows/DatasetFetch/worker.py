from lib.db_vintage450k import client, COLLECTION_NAME
from hatchet import hatchet
from lib.utilitas import download, json_dumps, sha256
import boto3
import numpy
import os
import tempfile


S3_BUCKET = 'testing-01'
S3_ENDPOINT = os.getenv('S3_ENDPOINT', 'http://100.126.253.54:8333')

s3 = boto3.client('s3', endpoint_url=S3_ENDPOINT)


@hatchet.workflow(name='DatasetFetch', schedule_timeout='30m', on_events=['dataset:fetch'])
class DatasetFetchWorkflow:
    @hatchet.step(timeout='10m')  # retries=3
    def download_data(self, context):
        # https://docs.hatchet.run/home/features/timeouts
        # context.refresh_timeout("15s")
        args = context.workflow_input()
        meta_items = args['meta_items']
        dataset = args['dataset']
        task_hash = sha256(json_dumps(meta_items))
        temp_path = tempfile.TemporaryDirectory(suffix=f'-{task_hash}')
        results = []
        for meta_item in meta_items:
            url = meta_item['image_url']
            url_hash = sha256(url)
            print(f'✨ Processing url: {url}')
            filename = os.path.join(temp_path.name, f'{url_hash}.jpg')
            try:
                meta_item['filename'] = download(url, filename)
                print(f'Downloaded {url} to: {filename}')
                s3_key = os.path.join(dataset, f'{url_hash}.jpg')
                s3.upload_file(filename, S3_BUCKET, s3_key)
                meta_item['s3_url'] = f's3://{S3_BUCKET}/{s3_key}'
                print(f"Uploaded to S3: {meta_item['s3_url']}")
                results.append({
                    'url': meta_item['image_url'],
                    'caption': meta_item['long_caption'],
                    'hash': url_hash,
                    'vector': numpy.zeros(768).tolist(),
                    'origin_hash': meta_item['hash'],
                    'origin_width': meta_item['width'],
                    'origin_height': meta_item['height'],
                    'origin_storage_id': meta_item['s3_url'],
                    'processed_storage_id': '',
                    'processed_width': 0,
                    'processed_height': 0,
                    'aspect_ratio': meta_item['width'] / meta_item['height'],
                })
            except Exception as e:
                print(f'Error handling {url}: {e}')
        return {'meta_items': results}

    @hatchet.step(parents=['download_data'], timeout='10m')
    def process_data(self, context):
        previous_result = context.step_output(step='download_data')
        print(f"🔥 Batch inserting {len(previous_result['meta_items'])} "
              + "meta into database...")
        try:
            client.insert(
                collection_name=COLLECTION_NAME,
                data=previous_result['meta_items']
            )
            print('👌 Done!')
        except Exception as e:
            print(f'Error handling meta: {e}')
        return {'meta_items': previous_result['meta_items']}


if __name__ == '__main__':
    worker = hatchet.worker('DatasetFetch')
    worker.register_workflow(DatasetFetchWorkflow())
    worker.start()
