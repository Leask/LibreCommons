import os
import sys

import ir_datasets
import ir_measures
import torch
import time
from ir_measures import ScoredDoc
from sentence_transformers import CrossEncoder
from transformers import AutoModelForSequenceClassification, AutoTokenizer

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
from lib.dataset import init
from lib.text import encode as encode_text

DATASET_ID = 'msmarco-passage/trec-dl-2019'

MEASURES = [
    ir_measures.nDCG@10,
    ir_measures.RR@10,
    ir_measures.Recall@100,
    ir_measures.AP@100,
]

MAX_DISTANCE = 2
MAX_SCORE = 50
vector_weight = 1.0
bm25_weight = 0.0

ds = init('ms_marco_embed')

rerankmodel = AutoModelForSequenceClassification.from_pretrained(
        'BAAI/bge-reranker-v2-m3',
        torch_dtype="auto",
        trust_remote_code=True,
)

reranktokenizer = AutoTokenizer.from_pretrained('BAAI/bge-reranker-v2-m3')

rerankmodel.half().to('cuda') # or 'cpu' if no GPU is available
rerankmodel.eval()

cross_encoder = CrossEncoder("cross-encoder/ms-marco-MiniLM-L12-v2", activation_fn=torch.nn.Sigmoid())

def fusion_sort_key(result, vector_weight=0.6, bm25_weight=0.4):
    distance = result['distance'] if result['distance'] is not None else MAX_DISTANCE
    score = result['score'] if 'score' in result and result['score'] is not None else 0
    normalized_score = score / MAX_SCORE
    normalized_distance = 1 - (distance / MAX_DISTANCE)
    fusion_score = vector_weight * normalized_distance + bm25_weight * normalized_score
    return fusion_score


def search_embedding(tp_resp, top_k):
    # Embedding phrases
    print("> Embedding phrases...")
    eb_resp = encode_text(tp_resp["sentences"], query=True)

    # Embedding phrases search
    print("> Embedding vector search...")
    e_res = []
    for e in eb_resp:
        e_res.append(ds.query(
            f"""SELECT source_id, chunk_text,
            (vector <=> %s::vector) as distance,
            ((2 - (vector <=> %s::vector)) / 2) as similarity
            FROM {ds.get_table_name()} order by (vector <=> %s::vector) ASC OFFSET %s LIMIT %s""",
            (e, e, e, 0, top_k)
        ))

    # Unique embedding phrases search results
    unique_e_res = {}
    for result_set in e_res:
        for row in result_set:
            result_id = row['source_id']
            result_distance = row['distance']
            if result_id not in unique_e_res or result_distance < unique_e_res[result_id]['distance']:
                unique_e_res[result_id] = row
    e_res = sorted(list(unique_e_res.values()), key=lambda x: x['distance'])
    return e_res

def search_bm25(tp_resp, top_k):
    # BM25 search
    print("> BM25 search...")
    b_res = []
    for b in tp_resp['keywords']:
        b = b.replace("'", r"\'")
        b = b.replace('"', r'\"')
        b = b.replace(":", r" ")
        b = b.replace("(", " ")
        b = b.replace(")", " ")
        b = b.replace("{", " ")
        b = b.replace("}", " ")
        b = b.replace("-", " ")
        b = b.replace("*", " ")
        b = " ".join(b.split())
        b_res.append(ds.query(
            f"""SELECT source_id, chunk_text, paradedb.score(chunk_text) as score
            FROM {ds.get_table_name()} WHERE chunk_text @@@ %s
            ORDER BY score DESC OFFSET %s LIMIT %s""",
            (b, 0, top_k)
        ))

    # Unique BM25 search results
    unique_b_res = {}
    for result_set in b_res:
        for row in result_set:
            result_id = row['source_id']
            result_score = row['score']
            if result_id not in unique_b_res or result_score > unique_b_res[result_id]['score']:
                unique_b_res[result_id] = row
    b_res = sorted(
        list(unique_b_res.values()),
        key=lambda x: x['score'],
        reverse=True
    )
    return b_res

def search(topic, top_k=100, mode="hybrid"):
    tp_resp = {"sentences": [topic], "keywords": [topic]}
    start_time = time.time()
    if mode == "bm25" or mode == "hybrid":
        b_res = search_bm25(tp_resp, top_k)
        if mode == "bm25":
            return b_res

    e_res = search_embedding(tp_resp, top_k)
    if mode == "embedding":
        return e_res
    end_time = time.time()
    offset = end_time - start_time
    print(f"searching: {offset} seconds")

    # Merge Vector and BM25 search results
    merged_results = {}
    for row in e_res:
        result_id = row['source_id']
        merged_results[result_id] = {
            **row,
            'score': None
        }
    for row in b_res:
        result_id = row['source_id']
        if result_id in merged_results:
            merged_results[result_id].update(row)
        else:
            merged_results[result_id] = {
                **row,
                'distance': None,
                'similarity': None
            }
    m_res = sorted(merged_results.values(
    ), key=lambda x: x['distance'] if x['distance'] is not None else MAX_DISTANCE)

    for r in m_res:
        fusion_score = fusion_sort_key(r, vector_weight=vector_weight, bm25_weight=bm25_weight)
        r["fusion_score"] = fusion_score

    m_res = sorted(m_res, key=lambda r: r["fusion_score"] , reverse=True)
    return m_res, offset

def run_ir(queries_iterator, max_results_per_query=100):
    ranked_results = []
    reranked_results = []
    bgereranked_results = []

    all_duration = 0
    queries_count = 0
    for idx, query in enumerate(queries_iterator):
        queries_count += 1
        query_id = query.query_id
        query_text = query.text

        mode = "hybrid"

        res, duration = search(query_text, top_k=max_results_per_query, mode=mode)
        all_duration += duration
        for r in res:
            if mode == "bm25":
                ranked_results.append(ScoredDoc(query_id, str(r["source_id"]), r["score"]))
            elif mode == "embedding":
                normalized_distance = 1 - (r["distance"]/ MAX_DISTANCE)
                ranked_results.append(ScoredDoc(query_id, str(r["source_id"]), normalized_distance))
            else:
                ranked_results.append(ScoredDoc(query_id, str(r["source_id"]), r["fusion_score"]))

        rerank_res = cross_encoder_rerank(query.text, res)
        for r in rerank_res:
            reranked_results.append(ScoredDoc(query_id, str(r["source_id"]), r["score"]))


        bgererank_res = bge_rerank(query.text, res)
        for r in bgererank_res:
            bgereranked_results.append(ScoredDoc(query_id, r, bgererank_res[r]))

    print("avarage search duration:", all_duration/queries_count)
    return ranked_results, reranked_results, bgereranked_results

def cross_encoder_rerank(query, res):
    sentence_pairs = [[query, doc["chunk_text"]] for doc in res]
    cross_scores = cross_encoder.predict(sentence_pairs)

    rerank_res  = []
    for idx, r in enumerate(res):
        newr = r.copy()
        newr["score"] = cross_scores[idx].item()
        rerank_res.append(newr)
    new_rerank_res = sorted(rerank_res, key=lambda x: x['score'], reverse=True)
    return new_rerank_res

def bge_rerank(query, res):
    sentence_pairs = [[query, doc["chunk_text"]] for doc in res]

    with torch.no_grad():
        inputs = reranktokenizer(sentence_pairs, padding=True, truncation=True, return_tensors='pt', max_length=512)
        inputs = inputs.to('cuda')
        outputs = rerankmodel(**inputs, return_dict=True).logits.view(-1, ).float()
        scores = torch.sigmoid(outputs).detach().cpu().tolist()
        del inputs
        del outputs
    rerank_run_item = {}
    for idx, doc in enumerate(res):
      rerank_run_item[str(doc["source_id"])] = scores[idx]
    rerank_run_item = {k: v for k, v in sorted(rerank_run_item.items(), key=lambda item: item[1], reverse=True)}
    return rerank_run_item

if __name__ == "__main__":
    print(f"Loading dataset: {DATASET_ID}")
    try:
        dataset = ir_datasets.load(DATASET_ID)
    except Exception as e:
        print(f"Error loading dataset {DATASET_ID}.")
        print("Ensure the dataset ID is correct and you have internet access for the first download.")
        print("Underlying loaders like 'ir_datasets' might be needed (`pip install ir_datasets`).")
        print(f"Error details: {e}")
        exit(1)

    queries = dataset.queries_iter()
    qrels = dataset.qrels_iter()

    run_iterator, reranked_run_iterator, llmreranked_run_iterator = run_ir(queries, max_results_per_query=30)

    print(f"\nCalculating measures: {[str(m) for m in MEASURES]}...")
    results = ir_measures.calc_aggregate(MEASURES, qrels, run_iterator)
    print(results)
    print("reranked cross-encoder:")
    qrels = dataset.qrels_iter()
    results = ir_measures.calc_aggregate(MEASURES, qrels, reranked_run_iterator)
    print(results)

    print("reranked bge:")
    qrels = dataset.qrels_iter()
    results = ir_measures.calc_aggregate(MEASURES, qrels, llmreranked_run_iterator)
    print(results)

