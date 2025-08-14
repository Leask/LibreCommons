# Note:
# This module is used to query the arxiv dataset.
# The dataset is stored in the following files:
# 1. ts_arxiv.dump: The main table of the arxiv dataset.
# 2. ts_arxiv_embed_abstract_srv.dump: The table of the abstract embeddings.
# 3. ts_arxiv_embed_section_text_srv.dump: The table of the section text embeddings.
# 4. ts_arxiv_sections.dump: The table of the section text.

from lib.text import encode as encode_text
from lib.dataset import init

SUB_QUERY_COUNT = 10
MAX_DISTANCE = 2
MAX_SCORE = 50

ds_arxiv = init('arxiv')
ds_abstract_embed = init('arxiv_embed_abstract')
ds_section_embed = init('arxiv_embed_section_text')
ds_section_text = init('arxiv_sections')

def query_abstract_by_vector(vectors, offset=0, limit=SUB_QUERY_COUNT):
    res = {}
    for vector in vectors:
        res_query = ds_abstract_embed.query(
            f"""SELECT id, (vector <=> %s) as distance,
            ((2 - (vector <=> %s)) / 2) as similarity
            FROM {ds_abstract_embed.get_table_name()}
            ORDER BY (vector <=> %s) ASC
            OFFSET %s LIMIT %s""",
            (vector, vector, vector, offset, limit)
        )
        for row in res_query:
            res[row['id']] = {**row, 'score': fusion_sort_key(row)}
    return res

def query_section_by_vector(vectors, offset=0, limit=SUB_QUERY_COUNT):
    res = {}
    for vector in vectors:
        res_query = ds_section_embed.query(
            f"""SELECT id, (introduction_vector <=> %s) as distance,
            ((2 - (introduction_vector <=> %s)) / 2) as similarity
            FROM {ds_section_embed.get_table_name()}
            ORDER BY (introduction_vector <=> %s) ASC
            OFFSET %s LIMIT %s""",
            (vector, vector, vector, offset, limit)
        )
        for row in res_query:
            res[row['id']] = {**row, 'score': fusion_sort_key(row)}
    return res

def query_abstract_by_bm25(keywords, offset=0, limit=SUB_QUERY_COUNT):
    res = {}
    for keyword in keywords:
        keyword = keyword.replace("'", r"\'")
        res_query = ds_arxiv.query(
            f"""SELECT id, paradedb.score(id) as bm25_score
            FROM {ds_arxiv.get_table_name()}
            WHERE title @@@ %s OR abstract @@@ %s
            ORDER BY bm25_score DESC OFFSET %s LIMIT %s""",
            (keyword, keyword, offset, limit)
        )
        for row in res_query:
            res[row['id']] = {**row, 'score': fusion_sort_key(row)}
    return res

def query_section_by_bm25(keywords, offset=0, limit=SUB_QUERY_COUNT):
    res = {}
    for keyword in keywords:
        keyword = keyword.replace("'", r"\'")
        res_query = ds_section_text.query(
            f"""SELECT id, paradedb.score(id) as bm25_score
            FROM {ds_section_text.get_table_name()}
            WHERE introduction_text @@@ %s
            ORDER BY bm25_score DESC OFFSET %s LIMIT %s""",
            (keyword, offset, limit)
        )
        for row in res_query:
            res[row['id']] = {**row, 'score': fusion_sort_key(row)}
    return res

def fusion_sort_key(result):
    distance = result['distance'] if result.get('distance') is not None else MAX_DISTANCE
    bm25_score = result['bm25_score'] if result.get('bm25_score') is not None else 0
    normalized_score = bm25_score / MAX_SCORE
    normalized_distance = 1 - (distance / MAX_DISTANCE)
    vector_weight = 0.6
    bm25_weight = 0.4
    score = vector_weight * normalized_distance + bm25_weight * normalized_score
    return score

def query(topic):
    topic = 'omputer graphic'
    keywords = topic.split(' ')
    embed_topic = encode_text([topic], query=True)
    vectors = ['[' + ','.join(map(str, x)) + ']' for x in embed_topic]
    res_abstract = query_abstract_by_vector(vectors)
    res_section = query_section_by_vector(vectors)
    result_dict = {}
    for rs in [res_abstract, res_section]:
        for key in rs:
            if key not in result_dict:
                result_dict[key] = rs[key]
            else:
                result_dict[key]['distance'] = min(result_dict[key].get('distance', MAX_DISTANCE), rs[key]['distance'])
                result_dict[key]['similarity'] = max(result_dict[key].get('similarity', 0), rs[key]['similarity'])
                result_dict[key]['score'] = max(result_dict[key].get('score', 0), rs[key]['score'])
    res_abstract = query_abstract_by_bm25(keywords)
    res_section = query_section_by_bm25(keywords)
    for rs in [res_abstract, res_section]:
        for key in rs:
            if key not in result_dict:
                result_dict[key] = rs[key]
            else:
                result_dict[key]['bm25_score'] = max(result_dict[key].get('bm25_score', 0), rs[key]['bm25_score'])
                result_dict[key]['score'] = max(result_dict[key].get('score', 0), rs[key]['score'])
    result_list = sorted(result_dict.values(), key=lambda x: x['score'], reverse=True)
    print(result_list)
    return result_list

__all__ = [
    "query",
]
