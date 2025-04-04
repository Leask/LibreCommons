from lib.meta import parse_megalith_parquet
from lib.psql import query
from lib.text import encode


def load():
    file_path = '/Volumes/Betty/Datasets/ms_marco/v1.1/test-00000-of-00001.parquet'
    data = parse_megalith_parquet(file_path)
    limit = 1000
    cur = 0
    res = []
    query('pool_1', 'TRUNCATE TABLE ms_marco')
    while cur < limit:
        print('Loading:', data[cur]['id'], data[cur]['query'])
        print('Embedding...')
        chunks = encode(data[cur]['passages']['passage_text'])
        for i in range(len(data[cur]['passages']['passage_text'])):
            item = {
                'item_id': data[cur]['id'],
                'answers': [a.strip() for a in data[cur]['answers']],  # array
                'query': data[cur]['query'],  # string
                'passage_id': i,
                'passage_text': data[cur]['passages']['passage_text'][i],
                'is_selected': int(data[cur]['passages']['is_selected'][i]),
                'url': data[cur]['passages']['url'][i],
                'query_id': data[cur]['query_id'],
                'query_type': data[cur]['query_type'],
                'wellFormedAnswers': [a.strip() for a in data[cur]['wellFormedAnswers']],
                'vector': chunks[i],
            }
            res.append(item)
            query('pool_1', 'INSERT INTO ms_marco (item_id, answers, query, passage_text, is_selected, url, query_id, query_type, well_formed_answers, vector, passage_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)', (
                item['item_id'],
                item['answers'],
                item['query'],
                item['passage_text'],
                item['is_selected'],
                item['url'],
                item['query_id'],
                item['query_type'],
                item['wellFormedAnswers'],
                item['vector'],
                item['passage_id'],
            ))
        cur += 1
    return res


# data = pd.read_parquet(os.path.join(file_path, fn))
#     for i in tqdm(range(len(data)), colour="green", desc="Tokenizing:" + fn):
#         if docs_count >= max_docs:
#             break
#         query = data.iloc[i]['query']
#         query_id = data.iloc[i]['query_id']
#         passages_idx = 0
#         for rel, text in zip(data.iloc[i]['passages']['is_selected'], data.iloc[i]['passages']['passage_text']):

res = query(
    'pool_1', 'SELECT item_id FROM ms_marco group by item_id order by item_id')
ids = [r['item_id'] for r in res]

for id in ids:
    res = query(
        'pool_1', 'SELECT id, item_id FROM ms_marco WHERE item_id = %s ORDER BY id', (id,))
    for r in range(len(res)):
        print('fixed:', res[r]['id'], res[r]['item_id'], r)
        query('pool_1', 'UPDATE ms_marco SET passage_id = %s WHERE id = %s', (
            r, res[r]['id']))

# if __name__ == '__main__':
# load()
