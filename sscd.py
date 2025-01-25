from dataset import get_dataset
from lib.s3 import exists, get_url_by_key
from lib.utilitas import read_json, json_dumps
from lib.psql import get_table_name
import concurrent.futures
import os
import sys

SIMILARITY_THRESHOLD = 0.95
SIMILAR_BATCH = 100

# ALTER TABLE ds_cc12m ADD COLUMN similarity_t90 FLOAT, ADD COLUMN similar_to_t90 INT;
# CREATE INDEX index_ds_cc12m_similarity_t90 ON ds_cc12m(similarity_t90);
# CREATE INDEX index_ds_cc12m_similar_to_t90 ON ds_cc12m(similar_to_t90);
# CREATE INDEX index_ds_cc12m_similar_to_t90_null ON ds_cc12m(similar_to_t90) WHERE similar_to_t90 IS NULL;
# CREATE INDEX index_ds_cc12m_similar_to_t90_not_null ON ds_cc12m(similar_to_t90) WHERE similar_to_t90 IS NOT NULL;
DATASET = 'cc12m'
table = get_table_name(DATASET)
ds = get_dataset(DATASET)
SQL_PROCESSED = "processed_storage_id != ''"
SQL_SIMILARITY_CHECKED = 'similar_to_t90 IS NOT NULL'
SQL_SIMILARITY_NOT_CHECKED = 'similar_to_t90 IS NULL'


def pack_item(item):
    return {
        'id': item['id'], 'distance': item.get('distance'),
        'similarity': item.get('similarity'),
        'url': get_url_by_key(item['processed_storage_id']),
        'vector': item.get('vector')
    }


def search_similar(
    table,  vector, id=0, threshold=SIMILARITY_THRESHOLD,
    batch_size=SIMILAR_BATCH, pervious_result=[], recursion_depth=0
):
    # Convert similarity threshold (0-1) to distance threshold (0-2)
    distance = 2 * (1 - threshold)
    resp = ds.query(f"""SELECT id, processed_storage_id,
        (vector <=> %s) as distance,
        ((2 - (vector <=> %s)) / 2) as similarity FROM {table}
        WHERE id > %s AND {SQL_PROCESSED}
        AND (vector <=> %s) <= %s
        ORDER BY (vector <=> %s) ASC OFFSET %s LIMIT %s""", (  # AND {SQL_SIMILARITY_NOT_CHECKED}
        vector, vector, id, vector, distance,
        vector, len(pervious_result), batch_size
    ))
    resp = [pack_item(item) for item in resp]
    print(f'>>> Found {len(resp)} similar items in {table}'
          + f' with distance <= {distance} (threshold: {threshold})'
          + f' at recursion depth {recursion_depth}.')
    return search_similar(
        table,  vector, id=id, threshold=threshold, batch_size=batch_size,
        pervious_result=pervious_result + resp, recursion_depth=recursion_depth + 1
    ) if len(resp) == batch_size else pervious_result + resp


def get_next_item(table, id=0):
    resp = ds.query(
        f'SELECT id, processed_storage_id, vector FROM {table}'
        + f' WHERE id > %s AND {SQL_PROCESSED} AND {SQL_SIMILARITY_NOT_CHECKED}'
        + ' ORDER BY id ASC LIMIT 1', (id,)
    )
    return pack_item(resp[0]) if resp else None


def reset_similarity(table):
    print(f'>>> Resetting similarity data in {table}...')
    ds.query(
        f'UPDATE {table} SET similarity_t90 = NULL, similar_to_t90 = NULL WHERE {SQL_SIMILARITY_CHECKED}'
    )
    # sys.exit(0)


# RESET SIMILARITY DATA
reset_similarity(table)


ds.query('CREATE EXTENSION IF NOT EXISTS vector')
total_items = ds.query(
    f"SELECT COUNT(id) FROM {table} WHERE {SQL_PROCESSED} AND {SQL_SIMILARITY_NOT_CHECKED}"
)[0]['count']

print(f'Total items: {total_items}')

cur_item = get_next_item(table)
while cur_item:
    progress = f'{round(cur_item["id"] / total_items, 2)}%'
    print(
        f">>> Processing item: {cur_item['id']} / {total_items} ({progress}) => {cur_item['url']}"
    )
    resp = search_similar(table, cur_item['vector'], cur_item['id'])
    for item in resp:
        print(f'Similar item: {item["id"]} => {item["url"]}')
        ds.query(
            f'UPDATE {table} SET similarity_t90 = %s, similar_to_t90 = %s '
            + 'WHERE id = %s', (item['similarity'], cur_item['id'], item['id'])
        )
    cur_item = get_next_item(table, cur_item['id'])

print('Done!')
