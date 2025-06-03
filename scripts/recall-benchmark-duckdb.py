import os
import sys
import argparse
import ir_datasets
import ir_measures
from ir_measures import ScoredDoc, R, nDCG # Explicitly import R and nDCG
import duckdb
import torch
import numpy as np

# Setup project root
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)

# Imports from lib
from lib.text import encode as encode_text

DB_FILE = "beir_datasets.duckdb" # Same DB file as the processing script

def get_table_name(beir_dataset_key: str) -> str:
    """Generates a sanitized table name for DuckDB, consistent with processing script."""
    return f"beir_{beir_dataset_key.replace('/', '_').replace('-', '_')}"

def get_query_embedding(query_text: str) -> list:
    """Generates a normalized 128-dim embedding for the query text."""
    emb_list = encode_text([query_text], query=True, mrl=0) # Use query=True for query encoding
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

    embeddings_128 = full_embedding_tensor[:, :128]
    normalized_embeddings_128 = torch.nn.functional.normalize(embeddings_128, p=2, dim=1)
    
    return normalized_embeddings_128.cpu().numpy().tolist()[0]


def search_embedding_duckdb(conn: duckdb.DuckDBPyConnection, table_name: str, query_text: str, top_k: int = 100):
    """
    Searches for similar documents in DuckDB using vector similarity.
    """
    try:
        query_vector_list = get_query_embedding(query_text)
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


def benchmark_duckdb(beir_dataset_name_full: str, beir_dataset_key: str):
    """
    Runs the benchmark for a given BEIR dataset using DuckDB.
    """
    print(f"Loading BEIR dataset: {beir_dataset_name_full}")
    try:
        dev_dataset = ir_datasets.load(beir_dataset_name_full)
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

        for i, query_obj in enumerate(queries_for_run):
            query_id = str(query_obj.query_id) # Ensure query_id is string
            query_text = getattr(query_obj, 'text', "")

            if not query_text:
                print(f"Skipping query_id {query_id} due to empty text.")
                continue
            
            if (i + 1) % 10 == 0 or i == num_queries_to_simulate -1 : # Log progress
                 print(f"Processing query {i+1}/{num_queries_to_simulate}: ID {query_id}")

            # Results are (doc_id, similarity_score)
            search_results = search_embedding_duckdb(conn, table_name, query_text, top_k=100)
            
            for doc_id, score in search_results:
                run.append(ScoredDoc(query_id, str(doc_id), float(score))) # Ensure doc_id is string, score is float

        if not run:
            print("No results generated from search. Cannot compute metrics.")
            return
        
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
    args = parser.parse_args()

    beir_dataset_key = args.beir_dataset_name # e.g., "nfcorpus"
    full_beir_dataset_name = f"beir/{beir_dataset_key}" # e.g., "beir/nfcorpus"
    
    # The key used for table naming should be consistent with process_beir_dataset_duckdb.py
    # which is just the dataset name part (e.g. nfcorpus)
    
    benchmark_duckdb(full_beir_dataset_name, beir_dataset_key)

if __name__ == "__main__":
    main()
