import asyncio

# Note:
# This module is used to query the arxiv dataset.
# The dataset is stored in the following files:
# 1. ts_arxiv.dump: The main table of the arxiv dataset.
# 2. ts_arxiv_sections.dump: The table of the section text.

from lib.text import encode as encode_text
from lib.dataset import init

SUB_QUERY_COUNT = 10
MAX_DISTANCE = 2
MAX_SCORE = 50

BM25_CANDIDATE_MULTIPLIER = 5
ARXIV_TITLE_BM25_INDEX = 'public.ts_arxiv_title_index_bm25'
ARXIV_ABSTRACT_BM25_INDEX = 'public.ts_arxiv_abstract_index_bm25'
ARXIV_INTRODUCTION_BM25_INDEX = (
    'public.ts_arxiv_sections_introduction_text_index_bm25'
)


def build_bm25_query(keyword):
    keyword = ' '.join((keyword or '').split())
    keyword = keyword.replace('"', ' ')
    keyword = keyword.strip()
    if not keyword:
        return ''
    return f'"{keyword}"'


def bm25_candidate_k(final_k):
    return max(final_k, final_k * BM25_CANDIDATE_MULTIPLIER)

async def query_by_vector(ds_arxiv, vectors, offset=0, limit=SUB_QUERY_COUNT):
    res = {}
    for vector in vectors:
        res_query = await ds_arxiv.query(
            f"""SELECT id, (vector <=> %s) as distance,
            ((2 - (vector <=> %s)) / 2) as similarity
            FROM {ds_arxiv.get_table_name()}
            WHERE vector IS NOT NULL
            ORDER BY (vector <=> %s) ASC
            OFFSET %s LIMIT %s""",
            (vector, vector, vector, offset, limit)
        )
        for row in res_query:
            res[row['id']] = {**row, 'score': fusion_sort_key(row)}
    return res

async def query_abstract_by_bm25(
    ds_arxiv, keywords, offset=0, limit=SUB_QUERY_COUNT
):
    res = {}
    for keyword in keywords:
        query_text = build_bm25_query(keyword)
        if not query_text:
            continue
        res_query = await ds_arxiv.query(
            f"""WITH title_hits AS (
            SELECT h.ctid, h.score
            FROM psql_bm25s_query_hits(
                '{ARXIV_TITLE_BM25_INDEX}'::regclass,
                %s,
                %s
            ) AS h
            ), abstract_hits AS (
            SELECT h.ctid, h.score
            FROM psql_bm25s_query_hits(
                '{ARXIV_ABSTRACT_BM25_INDEX}'::regclass,
                %s,
                %s
            ) AS h
            ), bm25_hits AS (
            SELECT COALESCE(title_hits.ctid, abstract_hits.ctid) AS ctid,
                COALESCE(title_hits.score, 0) + COALESCE(abstract_hits.score, 0)
                AS bm25_score
            FROM title_hits
            FULL OUTER JOIN abstract_hits USING (ctid)
            )
            SELECT a.id, bm25_hits.bm25_score
            FROM {ds_arxiv.get_table_name()} AS a
            JOIN bm25_hits ON a.ctid = bm25_hits.ctid
            ORDER BY bm25_score DESC OFFSET %s LIMIT %s""",
            (
                query_text,
                bm25_candidate_k(limit),
                query_text,
                bm25_candidate_k(limit),
                offset,
                limit,
            )
        )
        for row in res_query:
            res[row['id']] = {**row, 'score': fusion_sort_key(row)}
    return res

async def query_section_by_bm25(
    ds_section_text, keywords, offset=0, limit=SUB_QUERY_COUNT
):
    res = {}
    for keyword in keywords:
        query_text = build_bm25_query(keyword)
        if not query_text:
            continue
        res_query = await ds_section_text.query(
            f"""WITH bm25_hits AS (
            SELECT h.ctid, h.score
            FROM psql_bm25s_query_hits(
                '{ARXIV_INTRODUCTION_BM25_INDEX}'::regclass,
                %s,
                %s
            ) AS h
            )
            SELECT s.id, bm25_hits.score AS bm25_score
            FROM {ds_section_text.get_table_name()} AS s
            JOIN bm25_hits ON s.ctid = bm25_hits.ctid
            ORDER BY bm25_score DESC OFFSET %s LIMIT %s""",
            (query_text, bm25_candidate_k(limit), offset, limit)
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

async def query_async(topic):
    keywords = topic.split(' ')
    embed_topic = encode_text([topic], query=True)
    vectors = ['[' + ','.join(map(str, x)) + ']' for x in embed_topic]
    ds_arxiv = await init('arxiv')
    ds_section_text = await init('arxiv_sections')
    res_abstract = await query_by_vector(ds_arxiv, vectors)
    result_dict = {}
    for rs in [res_abstract]:
        for key in rs:
            if key not in result_dict:
                result_dict[key] = rs[key]
            else:
                result_dict[key]['distance'] = min(result_dict[key].get('distance', MAX_DISTANCE), rs[key]['distance'])
                result_dict[key]['similarity'] = max(result_dict[key].get('similarity', 0), rs[key]['similarity'])
                result_dict[key]['score'] = max(result_dict[key].get('score', 0), rs[key]['score'])
    res_abstract = await query_abstract_by_bm25(ds_arxiv, keywords)
    res_section = await query_section_by_bm25(ds_section_text, keywords)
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


def query(topic):
    return asyncio.run(query_async(topic))

__all__ = [
    "query",
]
