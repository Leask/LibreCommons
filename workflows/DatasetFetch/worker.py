from hatchet import hatchet
import os


@hatchet.workflow(name='DatasetFetch', on_events=['dataset:fetch'])
class DatasetFetchWorkflow:
    @hatchet.step()
    async def download_data(self, context):
        urls = context.workflow_input()['urls']
        print(f'Worker: Downloading data from {urls}...')
        return {'urls': urls, 'data': f'raw_data_download_from_{urls}'}

    @hatchet.step(parents=['download_data'], timeout='10m')
    async def process_data(self, context):
        parents_output = context.step_output(step='download_data')
        processed_data = {
            'parents_output': parents_output,
            'processed_data': 'processed_ok'
        }
        print(f'Worker: Processing data: {processed_data}...')
        return {'urls': parents_output['urls'], 'processed_data': processed_data}


if __name__ == '__main__':
    worker = hatchet.worker('DatasetFetch')
    worker.register_workflow(DatasetFetchWorkflow())
    worker.start()
