from lib.dataset import SQL_PROCESSED, init
from lib.s3 import get_url_by_key


SQL_SIMILARITY_CHECKED = 'similar_to != 0'
SQL_SIMILARITY_NOT_CHECKED = 'similar_to < 1'
SIMILARITY_THRESHOLD = 0.999
SIMILAR_BATCH = 100


def pack_item(item):
    return {
        'id': item['id'], 'distance': item.get('distance'),
        'similarity': item.get('similarity'),
        'url': get_url_by_key(item['processed_storage_id']),
        'vector': item.get('vector')
    }


def search_similar(
    ds,  vector, id=0, threshold=SIMILARITY_THRESHOLD, batch_size=SIMILAR_BATCH,
    pervious_result=[], recursion_depth=0, render=None, origin=None
):
    # Convert similarity threshold (0-1) to distance threshold (0-2)
    distance = 2 * (1 - threshold)
    # AND {SQL_SIMILARITY_NOT_CHECKED} will cause vector failed
    resp = ds.query(f"""SELECT id, processed_storage_id,
        (vector <=> %s) as distance,
        ((2 - (vector <=> %s)) / 2) as similarity
        FROM {ds.get_table_name()}
        WHERE id > %s AND {SQL_PROCESSED} AND {SQL_SIMILARITY_NOT_CHECKED}
        AND (vector <=> %s) <= %s
        ORDER BY (vector <=> %s) ASC OFFSET %s LIMIT %s""", (
        vector, vector, id, vector, distance,
        vector, len(pervious_result), batch_size
    ))
    resp = [pack_item(item) for item in resp]
    if resp:
        print(f'>>> Found {len(resp)} similar items in {ds.get_table_name()}'
              + f' with distance <= {distance} (threshold: {threshold})'
              + f' at recursion depth {recursion_depth}.')
        if render:
            render([*([origin] if origin else []), *resp])
    return search_similar(
        ds,  vector, id=id, threshold=threshold, batch_size=batch_size,
        pervious_result=pervious_result + resp,
        recursion_depth=recursion_depth + 1
    ) if len(resp) == batch_size else pervious_result + resp


# import time
# SIMILAR_BATCH = 1
# def search_similar_exp(
#     ds,  vector, id=0, threshold=SIMILARITY_THRESHOLD, batch_size=SIMILAR_BATCH,
#     pervious_result=[], recursion_depth=0, render=None, origin=None
# ):
#     # Convert similarity threshold (0-1) to distance threshold (0-2)
#     distance, ctn = 2 * (1 - threshold), False
#     # str_time = time.time()
#     resp = ds.query(
#         f"""SELECT id, processed_storage_id,
#         (vector <=> %s) as distance,
#         ((2 - (vector <=> %s)) / 2) as similarity
#         FROM {ds.get_table_name()}
#         WHERE id > %s AND {SQL_PROCESSED} AND {SQL_SIMILARITY_NOT_CHECKED}
#         ORDER BY (vector <=> %s) ASC OFFSET %s LIMIT %s""",
#         (vector, vector, id, vector, len(pervious_result), batch_size)
#     )
#     # end_time = time.time()
#     # print(f'>>> Query time: {end_time - str_time:.2f} seconds.')
#     resp = [pack_item(item) for item in resp if item['distance'] <= distance]
#     if resp:
#         if resp[-1]['distance'] <= distance:
#             ctn = True
#         print(f'>>> Found {len(resp)} similar items in {ds.get_table_name()}'
#               + f' with distance <= {distance} (threshold: {threshold})'
#               + f' at recursion depth {recursion_depth}.')
#         if render:
#             render([*([origin] if origin else []), *resp])
#     return search_similar(
#         ds,  vector, id=id, threshold=threshold, batch_size=batch_size,
#         pervious_result=pervious_result + resp,
#         recursion_depth=recursion_depth + 1
#     ) if ctn else pervious_result + resp


def get_next_item(ds, id=0):
    resp = ds.query(
        f'SELECT id, processed_storage_id, vector'
        + f' FROM {ds.get_table_name()}'
        + f' WHERE id > %s AND {SQL_PROCESSED} AND {SQL_SIMILARITY_NOT_CHECKED}'
        + ' ORDER BY id ASC LIMIT 1', (id,)
    )
    return pack_item(resp[0]) if resp else None


def reset_similarity(ds):
    print(f'>>> Resetting similarity data in {ds.get_table_name()}...')
    ds.query(
        f'UPDATE {ds.get_table_name()} SET similarity = 0, similar_to = 0'
        + f' WHERE {SQL_SIMILARITY_CHECKED}'
    )


# https://stabilityai-public-packages.s3.us-west-2.amazonaws.com/Stable+Diffusion+3+Paper.pdf#page=13&zoom=100,48,457
def run_dataset(dataset, start_from=0, dry_run=True, reset=False, render=None):
    if dry_run and reset:
        raise ValueError("Dry run mode cannot be combined with reset option.")
    ds = init(dataset)
    if reset:
        reset_similarity(ds)
    total_items = ds.query(
        f'SELECT COUNT(id) FROM {ds.get_table_name()}'
    )[0]['count']
    print(f'Total items: {total_items}')
    cur_item = get_next_item(ds, id=start_from)
    while cur_item:
        progress = f"{round(cur_item['id'] / total_items * 100, 2)}%"
        print(
            f">>> Processing item: {cur_item['id']} / {total_items}"
            + f" ({progress}) => {cur_item['url']}"
        )
        resp = search_similar(
            ds, cur_item['vector'], cur_item['id'], render=render,
            origin=cur_item
        )
        for item in resp:
            print(
                f"    Similar item: {item['id']} ({item['similarity']} / {item['distance']}) => {item['url']}")
            if not dry_run:
                ds.query(
                    f'UPDATE {ds.get_table_name()}'
                    + f' SET similarity = %s, similar_to = %s'
                    + ' WHERE id = %s',
                    (item['similarity'], cur_item['id'], item['id'])
                )
        cur_item = get_next_item(ds, cur_item['id'])
    print('Done!')


__all__ = [
    'run_dataset',
]
