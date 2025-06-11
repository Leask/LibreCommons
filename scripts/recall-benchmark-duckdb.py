import os
import sys
import argparse
import ir_datasets
import ir_measures
from ir_measures import ScoredDoc, R, nDCG # Explicitly import R and nDCG
import duckdb
import time
import torch
import numpy as np
from numpy.typing import NDArray
import numba
import asyncio

# Setup project root
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)

# Imports from lib
from lib.text import encode as encode_text
from lib import text as lib_text_module
from teiencoder import text_encode_TEI

SCALAR_QUANTIZATION_LIMIT_8BIT = 0.3
SCALAR_QUANTIZATION_LIMIT_4BIT = 0.18 

@numba.njit(error_model="numpy", parallel=True)
def fast_8bit_uniform_scalar_quantize(
    emb_matrix: NDArray[np.float32], limit: float
) -> NDArray[np.uint8]:
    num_row, num_col = emb_matrix.shape
    assert limit > 0
    out = np.empty((num_row, num_col), dtype=np.uint8)
    bin_width = 2 * limit / 255
    for i in numba.prange(num_row):
        for j in range(num_col):
            out[i, j] = round(max(0, min(2 * limit, limit + emb_matrix[i, j])) / bin_width)
    return out

@numba.njit(error_model="numpy", parallel=True)
def fast_4bit_uniform_scalar_quantize(
    emb_matrix: NDArray[np.float32], limit: float
) -> NDArray[np.uint8]:
    num_row, num_col = emb_matrix.shape
    assert num_col % 2 == 0
    assert limit > 0
    out = np.empty((num_row, num_col // 2), dtype=np.uint8)
    bin_width = 2 * limit / 15
    for i in numba.prange(num_row):
        row = emb_matrix[i, :]
        for out_j in range(num_col // 2):
            # Pull out two values at a time.
            in_j = out_j * 2
            value1 = row[in_j]
            value2 = row[in_j + 1]

            # 4-bit quantize the values.
            value1 = round(max(0, min(2 * limit, limit + value1)) / bin_width)
            value2 = round(max(0, min(2 * limit, limit + value2)) / bin_width)

            # Pack the values into a single uint8.
            value_packed = (value1 << 4) | value2
            out[i, out_j] = value_packed
    return out


def get_table_name(beir_dataset_key: str) -> str:
    """Generates a sanitized table name for DuckDB, consistent with processing script."""
    return f"beir_{beir_dataset_key.replace('/', '_').replace('-', '_')}"

def get_query_embedding(query_text: str, mrl: int, quantization_level: str , backend: str) -> list:
    """Generates a normalized embedding for the query text."""

    #emb_list = asyncio.run(text_encode_TEI(query_text, query=True))

    if backend == "tei":
        emb_list = asyncio.run(text_encode_TEI(query_text, query=False))
    elif backend in ["transformers", "api"]:
        emb_list = encode_text([query_text], query=False, mrl=0) # mrl=0 to get full embedding
    else: # Should not happen due to arg choices
        print(f"Unknown embedding backend: {backend}. ")
    if not emb_list or not emb_list[0]:  # Check if embedding was generated
        print(f"Failed to generate embedding with backend {backend}. Skipping.")

    if not emb_list or not emb_list[0]:
        raise ValueError(f"Failed to generate embedding for query: {query_text}")

    full_embedding = emb_list[0]

    if isinstance(full_embedding, np.ndarray):
        full_embedding_tensor = torch.from_numpy(full_embedding).float()
    elif isinstance(full_embedding, list):
        full_embedding_tensor = torch.tensor(full_embedding, dtype=torch.float32)
    elif torch.is_tensor(full_embedding):
        full_embedding_tensor = full_embedding.float()
    else:
        raise TypeError(f"Unsupported embedding type for query: {query_text}")

    if full_embedding_tensor.ndim == 1:
        full_embedding_tensor = full_embedding_tensor.unsqueeze(0)

    if full_embedding_tensor.shape[1] < 128:
        raise ValueError(f"Query embedding dimension {full_embedding_tensor.shape[1]} is less than 128.")

    if mrl == 256 or mrl == 128:
        full_embedding_tensor = full_embedding_tensor[:, :mrl]
        full_embedding_tensor = torch.nn.functional.normalize(full_embedding_tensor, p=2, dim=1)

    if quantization_level=="int8":
        vec = full_embedding_tensor.cpu().numpy()
        vec_int8 = fast_8bit_uniform_scalar_quantize(vec, SCALAR_QUANTIZATION_LIMIT_8BIT)
        vector_int8_list = vec_int8.tolist()[0]
        return vector_int8_list
    elif quantization_level=="int4":
        vec = full_embedding_tensor.cpu().numpy()
        vec_int4 = fast_4bit_uniform_scalar_quantize(vec, SCALAR_QUANTIZATION_LIMIT_4BIT)
        vector_int4_list = vec_int4.tolist()[0]
        return vector_int4_list
    else:
        return full_embedding_tensor.cpu().numpy().tolist()[0]


def search_embedding_duckdb(conn: duckdb.DuckDBPyConnection, table_name: str, query_text: str, mrl: int, quantization_level: str, backend: str, top_k: int = 100):
    """
    Searches for similar documents in DuckDB using vector similarity.
    """
    try:
        query_vector_list = get_query_embedding(query_text, mrl, quantization_level, backend)
    except (ValueError, TypeError) as e:
        print(f"Error generating query embedding: {e}")
        return []

    sql = f"""
    SELECT doc_id, list_cosine_similarity(vector, ?) AS similarity
    FROM {table_name}
    WHERE vector IS NOT NULL 
    ORDER BY similarity DESC
    LIMIT ?;
    """
    # DuckDB expects parameters for list_cosine_similarity as a list/tuple
    params = (query_vector_list, top_k)
    
    try:
        results = conn.execute(sql, params).fetchall()
    except Exception as e:
        print(f"Error executing search query in DuckDB for query '{query_text[:50]}...': {e}")
        return []
        
    # Convert results to list of ScoredDoc-like tuples (query_id, doc_id, score)
    # query_id will be added by the calling benchmark function
    # doc_id is results[row_idx][0], similarity is results[row_idx][1]
    return [(row[0], row[1]) for row in results]


def benchmark_duckdb(DB_FILE, beir_dataset_name_full: str, beir_dataset_key: str, mrl: int, quantization_level: str, backend: str):
    """
    Runs the benchmark for a given BEIR dataset using DuckDB.
    """
    print(f"Loading BEIR dataset: {beir_dataset_name_full}")
    try:
        dev_dataset = ir_datasets.load(f"beir/{beir_dataset_name_full}")
    except Exception as e:
        print(f"Error loading BEIR dataset {beir_dataset_name_full}: {e}")
        return

    table_name = get_table_name(beir_dataset_key)
    conn = None

    try:
        print(f"Connecting to DuckDB database: {DB_FILE}")
        conn = duckdb.connect(database=DB_FILE, read_only=True) # Read-only for benchmarking
        
        # Check if table exists and has data
        try:
            count_res = conn.execute(f"SELECT COUNT(*) FROM {table_name} WHERE vector IS NOT NULL;").fetchone()
            if count_res is None or count_res[0] == 0:
                print(f"Error: Table '{table_name}' is empty or has no vectors. Ensure you run the processing script first.")
                return
            print(f"Found {count_res[0]} documents with vectors in table '{table_name}'.")
        except Exception as e:
            print(f"Error accessing table '{table_name}': {e}. Ensure it exists and was created by the processing script.")
            return


        qrels = list(dev_dataset.qrels_iter())
        if not qrels:
            print(f"Warning: No qrels found for {beir_dataset_name_full}. Cannot compute metrics.")
            return
        print(f"Loaded {len(qrels)} qrels.")

        run = []
        queries_for_run = list(dev_dataset.queries_iter())
        num_queries_to_simulate = len(queries_for_run)
        print(f"Processing {num_queries_to_simulate} queries...")

        start_time = time.time()
        for i, query_obj in enumerate(queries_for_run):
            query_id = str(query_obj.query_id) # Ensure query_id is string
            query_text = getattr(query_obj, 'text', "")

            if not query_text:
                print(f"Skipping query_id {query_id} due to empty text.")
                continue
            
            if (i + 1) % 10 == 0 or i == num_queries_to_simulate -1 : # Log progress
                 print(f"Processing query {i+1}/{num_queries_to_simulate}: ID {query_id}")

            # Results are (doc_id, similarity_score)
            search_results = search_embedding_duckdb(conn, table_name, query_text, mrl, quantization_level , backend, top_k=100)
            
            for doc_id, score in search_results:
                run.append(ScoredDoc(query_id, str(doc_id), float(score))) # Ensure doc_id is string, score is float

        end_time = time.time()

        duration = end_time - start_time
        if not run:
            print("No results generated from search. Cannot compute metrics.")
            return
        
        print(f"{num_queries_to_simulate} queries, in {duration} s")
        print(f"Generated {len(run)} scored documents for {num_queries_to_simulate} queries.")

        metrics = [
            R(rel=1)@100,
            nDCG@10
        ]

        print("Calculating evaluation metrics...")
        aggregated_results = ir_measures.calc_aggregate(metrics, qrels, run)

        print(f"\n--- Evaluation Results ({beir_dataset_name_full} on DuckDB) ---")
        for metric, value in aggregated_results.items():
            print(f"{str(metric):<20}: {value:.4f}")

    except Exception as e:
        print(f"An error occurred during the benchmark: {e}")
        import traceback
        traceback.print_exc()
    finally:
        if conn:
            conn.close()
            print("DuckDB connection closed.")


def main():
    parser = argparse.ArgumentParser(description="Run recall benchmark for a BEIR dataset using DuckDB.")
    parser.add_argument("beir_dataset_name", type=str, 
                        help="Name of the BEIR dataset to process (e.g., 'nfcorpus', 'scifact'). Do not include 'beir/' prefix.")
    parser.add_argument("db_name", type=str, 
                        help="duckdb filename")
    parser.add_argument("--backend", type=str, choices=['api', 'tei', 'transformers'], default='transformers',
                        help="Specify the embedding inference mode (default: tei).")
    parser.add_argument("--model_id", type=str, default=None,
                        help="Model ID for 'api' or 'transformers' mode.")
    parser.add_argument("--quantization", type=str, choices=['int8', 'int4'], default=None,
                        help="Specify quantization level: 'int8' or 'int4'. No quantization if not set.")
    parser.add_argument("--mrl", type=int, choices=[256, 128], default=768,
                        help="Specify mrl size: 256 or 128. default is 768 if not set.")
    args = parser.parse_args()

    beir_dataset_key = args.beir_dataset_name # e.g., "nfcorpus"
    quantization_level = args.quantization
    mrl = args.mrl

    backend = args.backend
    model_id = args.model_id

    print(f"Selected embedding inference backend: {backend}")
    if model_id:
        print(f"Specified model ID: {model_id}")

    if backend == "tei" and model_id:
        print(f"Warning: --model_id '{model_id}' is provided but will be ignored for 'tei' embedding mode.")

    if backend in ["transformers", "api"]:
        if model_id:
            print(f"Initializing lib.text with model: {model_id}")
            lib_text_module.init(model_id=model_id)
        else:
            print("Initializing lib.text with default model.")
            lib_text_module.init() # Initialize with default model in lib.text

    if quantization_level:
        print(f"Quantization level set to: {quantization_level}")
    else:
        print("No quantization will be applied.")

    parts = beir_dataset_key.split('/')
    if len(parts) > 1:
        short_name_extracted = parts[0]
    else:
        short_name_extracted = beir_dataset_key

    benchmark_duckdb(args.db_name, beir_dataset_key, short_name_extracted, mrl, quantization_level, backend)

if __name__ == "__main__":
    main()
