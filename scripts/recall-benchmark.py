import os
import sys
import argparse
import ir_datasets
import ir_measures
from ir_measures import ScoredDoc
from ir_measures import R, MAP, P, nDCG
import numpy as np

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
from lib.dataset import init_benchmark
from lib.text import encode as encode_text

colbert_model = None

def search_embedding_multi_vec(query, top_k=100):

    global colbert_model
    if not colbert_model:
        from pylate import models
        colbert_model = models.ColBERT(
                model_name_or_path="/data1/models/Reason-ModernColBERT/",
        )
        colbert_model.to("cuda")
        print(colbert_model)

    # Embedding phrases
    tablename = ds.get_table_name_benchmark()
    print("> Embedding phrases...")
    #eb_resp = encode_text([query], query=True, mrl=mrl)

    query_vector = colbert_model.encode(query, is_query=True)
    query_vector = query_vector.astype(np.float16)
    e = []
    for v in query_vector:
        e.append(v)

    vector_field = "vector_1"

    # Embedding phrases search
    print("> Embedding vector search...")
    e_res = []
    #for e in eb_resp:
    e_res.append(ds.query(
        f"""SELECT chunk_index, chunk_text,
        ({vector_field} @# %s::vector[]) as distance,
        ((2 - ({vector_field} @# %s::vector[])) / 2) as similarity
        FROM {tablename} order by ({vector_field} @# %s::vector[]) ASC OFFSET %s LIMIT %s""",
        (e, e, e, 0, top_k)
    ))

    # Unique embedding phrases search results
    unique_e_res = {}
    for result_set in e_res:
        for row in result_set:
            result_id = row['chunk_index']
            result_distance = row['distance']
            if result_id not in unique_e_res or result_distance < unique_e_res[result_id]['distance']:
                unique_e_res[result_id] = row
    e_res = sorted(list(unique_e_res.values()), key=lambda x: x['distance'])
    return e_res


def search_embedding(query, top_k=100, mrl=0):
    # Embedding phrases
    tablename = ds.get_table_name_benchmark()
    print("> Embedding phrases...")
    eb_resp = encode_text([query], query=True, mrl=mrl)
    vector_field = "vector_1"
    if mrl == 256:
        vector_field = "vector_2"
    elif mrl == 128:
        vector_field = "vector_3"

    # Embedding phrases search
    print("> Embedding vector search...")
    e_res = []
    for e in eb_resp:
        e_res.append(ds.query(
            f"""SELECT chunk_index, chunk_text,
            ({vector_field}<=> %s::vector) as distance,
            ((2 - ({vector_field} <=> %s::vector)) / 2) as similarity
            FROM {tablename} order by ({vector_field} <=> %s::vector) ASC OFFSET %s LIMIT %s""",
            (e, e, e, 0, top_k)
        ))

    # Unique embedding phrases search results
    unique_e_res = {}
    for result_set in e_res:
        for row in result_set:
            result_id = row['chunk_index']
            result_distance = row['distance']
            if result_id not in unique_e_res or result_distance < unique_e_res[result_id]['distance']:
                unique_e_res[result_id] = row
    e_res = sorted(list(unique_e_res.values()), key=lambda x: x['distance'])
    return e_res

def benchmark(dataset_name, short_name, mrl, db_type="vec"):
    global ds, tablename
    dev_dataset = ir_datasets.load(dataset_name)

    print(f"Initializing dataset connection for: {dataset_name} (short name: {short_name})")
    short_name = short_name.replace('/', '_').replace('-', '_')
    ds = init_benchmark(f"{short_name}_embed", db_type=db_type)
    tablename = ds.get_table_name_benchmark()
    print(f"Target table: {tablename}")


    # --- 2. 获取Qrels (相关性判断) ---
    # qrels是 (query_id, doc_id, relevance, iteration) 的元组列表/迭代器
    # BEIR数据集的relevance通常是 >0 的值表示相关。
    # 例如，NFCorpus的relevance可能是1, 2, 3。
    # ir_measures 的 R(rel=X) 中的 X 表示最低相关等级。
    # R(rel=1) 表示所有relevance >= 1的文档都被视为相关。
    qrels = list(dev_dataset.qrels_iter())

    print(f"加载了 {len(qrels)} 条相关性判断 (qrels)。")
    if not qrels:
        print("错误：未能加载qrels，无法进行评估。")
        exit()

    # --- 3. 准备你的系统运行结果 (Run File) ---
    # 这是你需要用你的IR系统实际生成的部分。
    # 运行结果应该是一个 (query_id, doc_id, score) 的元组列表/迭代器。
    # score 越高表示越相关。ir_measures会根据score排序来确定rank。
    run = []
    queries_for_run = list(dev_dataset.queries_iter()) # 获取所有查询

    num_queries_to_simulate = len(queries_for_run)

    for query_obj in queries_for_run[:num_queries_to_simulate]:
        query_id = query_obj.query_id
        if hasattr(query_obj, 'text'):
            query_text = query_obj.text
            if db_type == "vec":
                results = search_embedding(query_text, top_k=100, mrl=mrl)
            else:
                results = search_embedding_multi_vec(query_text, top_k=100)

            for r in results:
                run.append(ScoredDoc(query_id, r["chunk_index"], r["similarity"]))

    if not run:
        print("错误：未能生成虚拟运行结果。")
        exit()
    print(f"{len(run)} results ，{num_queries_to_simulate} queries")


    # --- 4. 定义你想要计算的Recall指标 (以及其他常用指标) ---
    metrics = [
        R(rel=1)@100,   # Recall at 100
        nDCG@10         # Normalized Discounted Cumulative Gain at 10 (默认使用qrels中的原始relevance值)
    ]

    # --- 5. 使用 ir_measures 计算指标 ---
    print("正在计算评估指标...")
    # calc_aggregate 会计算每个查询的指标，然后取平均值（或其他聚合方式）
    aggregated_results = ir_measures.calc_aggregate(metrics, qrels, run)

    print(f"\n--- 评估结果 ({dataset_name}) ---")
    for metric, value in aggregated_results.items():
        print(f"{str(metric):<20}: {value:.4f}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run recall benchmark for a given BEIR dataset.")
    parser.add_argument("dataset_name", type=str, help="Name of the dataset (e.g., 'beir/quora' or 'beir/quora/test').")
    parser.add_argument("mrl", type=int, help="mrl vector.  0/256/128, 0 is the full vector")
    parser.add_argument("--use-multi-vectors", action="store_true",
                        help="Use multi-vector embeddings instead of single vector embeddings.")
    args = parser.parse_args()

    # Extract short_name (e.g., "quora" from "beir/quora" or "beir/quora/test")
    parts = args.dataset_name.split('/')
    if len(parts) > 1:
        short_name_extracted = parts[1]
    else:
        # Fallback or error if the format is unexpected, though ir_datasets might handle it.
        # For now, let's assume the format "beir/dataset_name" or "beir/dataset_name/subset"
        print(f"Warning: Could not reliably extract short_name from '{args.dataset_name}'. Using the full name.")
        short_name_extracted = args.dataset_name

    if args.use_multi_vectors:
        benchmark(args.dataset_name, short_name_extracted, args.mrl, db_type="multi_vec")
    else:
        benchmark(args.dataset_name, short_name_extracted, args.mrl, db_type="vec")
