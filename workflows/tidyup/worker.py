from lib.coordination import heartbeat
from lib.dataset import init
from lib.psql import batch_insert
from psycopg.types.json import Jsonb
from tqdm import tqdm
import sys
import time

BATCH_SIZE = 100
buffer = []
dataset_name = None
ds = None
debug = False
JOB_NAME = 'tidyup'
LIVE_TIME = 60 * 60 * 24 # 24 hours


unprocessed_article_ids_condition = f"""
    WHERE (jsonb_array_length(article_ids) > 0
    OR jsonb_array_length(mesh_headings) > 0)
    AND article_ids_flat IS NULL
"""


def count_unprocessed_article_ids(ds):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()}
        {unprocessed_article_ids_condition}"""
    )[0]['count']


def count_unprocessed_pub_date_year(ds):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()}
        WHERE pub_date ~ '\\d{{4}}'
        AND pub_date_year IS NULL"""
    )[0]['count']


def get_unprocessed_article_ids(ds):
    worker_count, worker_order, _ = heartbeat(f'{JOB_NAME}-{ds.get_table_name()}', live_time=LIVE_TIME)
    begin_time = time.time()
    result = ds.query(
        f"""SELECT id, article_ids, mesh_headings FROM {ds.get_table_name()}
        {unprocessed_article_ids_condition} AND id %% %s = %s ORDER BY id ASC LIMIT %s""",
        (worker_count, worker_order, BATCH_SIZE)
    )
    end_time = time.time()
    if debug:
        print(f'🔍 Time taken to get unprocessed article ids: {end_time - begin_time} seconds')
    return result


def get_unprocessed_pub_date_year(ds):
    begin_time = time.time()
    result = ds.query(
        f"""SELECT id FROM {ds.get_table_name()}
        WHERE pub_date ~ '\\d{{4}}' AND pub_date_year IS NULL ORDER BY id ASC LIMIT %s""",
        (BATCH_SIZE,)
    )
    end_time = time.time()
    if debug:
        print(f'🔍 Time taken to get unprocessed pub date year: {end_time - begin_time} seconds')
    return [str(x['id']) for x in result]



def parse_MajorTopicYN(majorTopicYN):
    if majorTopicYN is None:
        return None
    return True if majorTopicYN == 'Y' else False


def update_article_ids_flat(ds, meta_items):
    if len(meta_items) == 0:
        return
    begin_time = time.time()
    sql = f'UPDATE {ds.get_table_name()} SET article_ids_flat = %s WHERE id = %s'
    result = batch_insert(sql, meta_items)
    end_time = time.time()
    if debug:
        print(f'🔍 Time taken to update article ids flat: {end_time - begin_time} seconds')
    return result


def update_mesh_headings(ds, meta_items):
    if len(meta_items) == 0:
        return
    begin_time = time.time()
    sql = f"""INSERT INTO {ds.get_table_name()} (
        article_id, DescriptorName, DescriptorUI, DescriptorMajor,
        QualifierName, QualifierUI, QualifierMajor
    ) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"""
    meta_items = [[
        x['article_id'], x['DescriptorName'], x['DescriptorUI'],
        x['DescriptorMajor'], x['QualifierName'], x['QualifierUI'],
        x['QualifierMajor']
    ] for x in meta_items]
    result = batch_insert(sql, meta_items)
    end_time = time.time()
    if debug:
        print(f'🔍 Time taken to update mesh headings: {end_time - begin_time} seconds')
    return result


def remap_article_ids_and_mesh_headings(ds, ds_mesh_headings, limit):
    print('⚙️ Remapping article ids and mesh headings...')
    total_unprocessed_article = count_unprocessed_article_ids(ds)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    meta_items = get_unprocessed_article_ids(ds)
    i = 0
    pbar = tqdm(total=total_unprocessed_article, desc='Processing', mininterval=0.1)
    while len(meta_items) > 0:
        to_update, to_insert = [], []
        for meta in meta_items:
            i += 1
            # print(f"Processing row {i} => {meta['id']} / {total_unprocessed_article}")
            article_ids_flat = {}
            for obj_id in meta['article_ids']:
                article_ids_flat[obj_id['IdType']] = obj_id['Value']
            to_update.append([Jsonb(article_ids_flat), meta['id']])
            for desc in meta['mesh_headings']:
                for qual in desc['Qualifiers'] if len(desc['Qualifiers']) > 0 else [{
                    'QualifierName': None,
                    'QualifierUI': None,
                    'MajorTopicYN': None,
                }]:
                    to_insert.append({
                        'article_id': meta['id'],
                        'DescriptorName': desc['DescriptorName'],
                        'DescriptorUI': desc['DescriptorUI'],
                        'DescriptorMajor': parse_MajorTopicYN(desc['MajorTopicYN']),
                        'QualifierName': qual['QualifierName'],
                        'QualifierUI': qual['QualifierUI'],
                        'QualifierMajor': parse_MajorTopicYN(qual['MajorTopicYN']),
                    })
            pbar.update()
        update_mesh_headings(ds_mesh_headings, to_insert)
        update_article_ids_flat(ds, to_update)
        if i >= limit > 0:
            break
        meta_items = get_unprocessed_article_ids(ds)
    print('🎉 All Done!')


def parse_pub_date_year(ds, limit):
    print('⚙️ Parsing pub date year...')
    total_unprocessed_article = count_unprocessed_pub_date_year(ds)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    ids = get_unprocessed_pub_date_year(ds)
    pbar = tqdm(total=total_unprocessed_article, desc='Processing', mininterval=0.1)
    while len(ids) > 0:
        sql = f"""UPDATE {ds.get_table_name()}
        SET pub_date_year = substring(pub_date from '\\d{{4}}')::smallint
        WHERE id IN ({','.join(ids)})"""
        ds.query(sql)
        pbar.update(len(ids))
        ids = get_unprocessed_pub_date_year(ds)
    print('🎉 All Done!')


def run(name, source = None, limit = 0):
    global buffer, dataset_name, ds
    dataset_name = name
    try:
        ds = init(dataset_name)
    except Exception as e:
        print(f"❌ Unable to init src-dataset: {dataset_name}. Error: {e}")
        sys.exit(1)
    match name:
        case 'medpub':
            match source:
                case 'id_mesh':
                    ds_mesh_headings = init('medpub_mesh_headings')
                    return remap_article_ids_and_mesh_headings(ds, ds_mesh_headings, limit)
                case 'year':
                    return parse_pub_date_year(ds, limit)
                case _:
                    raise ValueError(f'Unsupported source: {source}')
        case _:
            raise ValueError(f'Unsupported dataset: {name}')


__all__ = [
    'run'
]
