import os
import sys
import ir_datasets
import torch
import time
import argparse
import duckdb
import numpy as np
from numpy.typing import NDArray
import numba
import asyncio

# Setup project root
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
from lib.text import encode as encode_text
from lib import text as lib_text_module # Added for model initialization

from teiencoder import text_encode_TEI

DB_FILE = "beir_datasets.duckdb"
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
    """Generates a sanitized table name for DuckDB."""
    return f"beir_{beir_dataset_key.replace('/', '_').replace('-', '_')}"

def init_table(conn: duckdb.DuckDBPyConnection, table_name: str, mrl:int, quantization_level: str):
    """Creates the table in DuckDB if it doesn't exist."""
    vector_type = "float"

    if quantization_level == "int8":
        vector_type = "UTINYINT"
    elif quantization_level == "int4":
        vector_type = "UTINYINT"
        mrl = int(mrl/2)


    create_table_sql = f"""
    CREATE TABLE IF NOT EXISTS {table_name} (
        doc_id TEXT PRIMARY KEY,
        title TEXT,
        url TEXT,
        text TEXT,
        vector {vector_type}[{mrl}]
    );
    """
    conn.execute(create_table_sql)
    print(f"Table '{table_name}' ensured in '{DB_FILE}'.")

def load_data(conn: duckdb.DuckDBPyConnection, table_name: str, beir_dataset_name_full: str):
    """Loads data from the BEIR dataset into DuckDB."""
    print(f"Loading BEIR dataset: {beir_dataset_name_full} into table {table_name}")
    try:
        dataset = ir_datasets.load(beir_dataset_name_full)
    except Exception as e:
        print(f"Error loading BEIR dataset {beir_dataset_name_full}: {e}")
        return

    docs_to_insert_tuples = []
    for doc in dataset.docs_iter():
        doc_id = str(doc.doc_id)  # Ensure doc_id is string
        title = getattr(doc, 'title', "")
        url = getattr(doc, 'url', "")
        text_content = getattr(doc, 'text', "")
        if text_content and text_content.strip():  # Only consider if text is not empty
            docs_to_insert_tuples.append((doc_id, title, url, text_content))

    if not docs_to_insert_tuples:
        print("No documents found in the dataset to load.")
        return

    print(f"Attempting to insert {len(docs_to_insert_tuples)} documents into {table_name}...")
    inserted_count = 0
    skipped_count = 0
    
    insert_sql = f"INSERT INTO {table_name} (doc_id, title, url, text) VALUES (?, ?, ?, ?) ON CONFLICT(doc_id) DO NOTHING;"
    
    for doc_tuple in docs_to_insert_tuples:
        try:
            cursor = conn.execute(insert_sql, doc_tuple)
            if cursor.rowcount > 0:
                inserted_count += 1
            else:
                skipped_count += 1  # Skipped due to conflict
        except Exception as e:
            print(f"Error inserting doc_id {doc_tuple[0]}: {e}")
            skipped_count += 1
            
    print(f"Finished loading data: {inserted_count} documents inserted, {skipped_count} documents skipped (e.g., due to conflict or error).")


def update_vectors(conn: duckdb.DuckDBPyConnection, table_name: str, mrl: int, quantization_level:str, embedding_mode: str):
    """Generates embeddings for records and updates them."""
    print(f"Starting vector update process for table: {table_name} using {embedding_mode} mode.")

    batch_fetch_size = 1000
    total_processed_records = 0
    total_updated_records = 0

    while True:
        query_sql = f"SELECT doc_id, text FROM {table_name} WHERE vector IS NULL LIMIT {batch_fetch_size};"
        try:
            # fetchall() returns a list of tuples
            results = conn.execute(query_sql).fetchall()
        except Exception as e:
            print(f"Error querying database for records to update: {e}")
            break

        if not results:
            print("No more records to process for vector generation.")
            break
        
        current_batch_size = len(results)
        total_processed_records += current_batch_size
        print(f"Processing a batch of {current_batch_size} records for vector generation...")

        records_to_update_params = []  # List of (vector_list, doc_id)

        for row_tuple in results:  # row_tuple is (doc_id, text)
            doc_id_val = row_tuple[0]
            text_content = row_tuple[1]

            if not text_content or not text_content.strip():
                print(f"Skipping record ID {doc_id_val} due to empty or missing text.")
                continue

            try:
                if embedding_mode == "tei":
                    emb_list = asyncio.run(text_encode_TEI(text_content, query=False))
                elif embedding_mode in ["transformers", "api"]:
                    emb_list = encode_text([text_content], query=False, mrl=0) # mrl=0 to get full embedding
                else: # Should not happen due to arg choices
                    print(f"Unknown embedding mode: {embedding_mode}. Skipping ID {doc_id_val}.")
                    continue
                    
                if not emb_list or not emb_list[0]: # Check if embedding was generated
                    print(f"Failed to generate embedding for ID {doc_id_val} using {embedding_mode} mode. Skipping.")
                    continue
                
                full_embedding = emb_list[0]
                
                if isinstance(full_embedding, np.ndarray):
                    full_embedding_tensor = torch.from_numpy(full_embedding).float()
                elif isinstance(full_embedding, list):
                    full_embedding_tensor = torch.tensor(full_embedding, dtype=torch.float32)
                elif torch.is_tensor(full_embedding):
                    full_embedding_tensor = full_embedding.float()
                else:
                    print(f"Unsupported embedding type for ID {doc_id_val}. Skipping.")
                    continue

                if full_embedding_tensor.ndim == 1:
                    full_embedding_tensor = full_embedding_tensor.unsqueeze(0)

                if full_embedding_tensor.shape[1] < 128:
                    print(f"Embedding dimension for ID {doc_id_val} is {full_embedding_tensor.shape[1]} (less than 128). Skipping.")
                    continue

                if mrl == 256 or mrl == 128:
                    full_embedding_tensor = full_embedding_tensor[:, :mrl]
                    full_embedding_tensor = torch.nn.functional.normalize(full_embedding_tensor, p=2, dim=1)

                if quantization_level == "int8":
                    vec = full_embedding_tensor.cpu().numpy()
                    vec_int8 = fast_8bit_uniform_scalar_quantize(vec, SCALAR_QUANTIZATION_LIMIT_8BIT)
                    vector_int8_list = vec_int8.tolist()[0]
                    records_to_update_params.append((vector_int8_list, doc_id_val))
                elif quantization_level == "int4":
                    vec = full_embedding_tensor.cpu().numpy()
                    vec_int4 = fast_4bit_uniform_scalar_quantize(vec, SCALAR_QUANTIZATION_LIMIT_4BIT)
                    vector_int4_list = vec_int4.tolist()[0]
                    records_to_update_params.append((vector_int4_list, doc_id_val))
                else:
                    vector_list = full_embedding_tensor.cpu().numpy().tolist()[0]
                    records_to_update_params.append((vector_list, doc_id_val))
            except Exception as e:
                print(f"Error encoding text or preparing embeddings for ID {doc_id_val}: {e}")
                # import traceback; traceback.print_exc() # Uncomment for detailed debugging

        if records_to_update_params:
            update_query = f"UPDATE {table_name} SET vector = ? WHERE doc_id = ?"
            try:
                start_time = time.time()
                conn.executemany(update_query, records_to_update_params)
                duration = time.time() - start_time
                num_attempted_updates = len(records_to_update_params)
                total_updated_records += num_attempted_updates
                print(f"Successfully submitted updates for {num_attempted_updates} records in this batch. Time: {duration:.2f}s")
            except Exception as e:
                print(f"Error during batch vector update: {e}")
        else:
            if current_batch_size > 0:
                 print(f"No records in the current batch of {current_batch_size} required an update or could be processed.")

    print(f"Finished updating vectors. Total records fetched for processing: {total_processed_records}. Total records updated with vectors: {total_updated_records}.")


def main():
    parser = argparse.ArgumentParser(description="Load a BEIR dataset into DuckDB and generate 128-dim text embeddings.")
    parser.add_argument("beir_dataset_name", type=str, 
                        help="Name of the BEIR dataset to process (e.g., 'nfcorpus', 'scifact'). Do not include 'beir/' prefix.")
    parser.add_argument("--quantization", type=str, choices=['int8', 'int4'], default=None,
                        help="Specify quantization level: 'int8' or 'int4'. No quantization if not set.")
    parser.add_argument("--mrl", type=int, choices=[256, 128], default=768,
                        help="Specify mrl size: 256 or 128. default is 768 if not set.")
    parser.add_argument("--db_file", type=str, default=DB_FILE,
                        help="Path to the DuckDB database file (default: beir_datasets.duckdb).")
    parser.add_argument("--embedding_mode", type=str, choices=['api', 'tei', 'transformers'], default='tei',
                        help="Specify the embedding inference mode (default: tei).")
    parser.add_argument("--model_id", type=str, default=None,
                        help="Model ID for 'api' or 'transformers' mode.")
    args = parser.parse_args()

    beir_dataset_key = args.beir_dataset_name
    quantization_level = args.quantization
    mrl = args.mrl
    db_file_path = args.db_file
    embedding_mode = args.embedding_mode
    model_id = args.model_id

    print(f"Selected embedding mode: {embedding_mode}")
    if model_id:
        print(f"Specified model ID: {model_id}")

    if embedding_mode == "tei" and model_id:
        print(f"Warning: --model_id '{model_id}' is provided but will be ignored for 'tei' embedding mode.")

    if embedding_mode in ["transformers", "api"]:
        if model_id:
            print(f"Initializing lib.text with model: {model_id}")
            lib_text_module.init(model_name=model_id)
        else:
            print("Initializing lib.text with default model.")
            lib_text_module.init() # Initialize with default model in lib.text

    if quantization_level:
        print(f"Quantization level set to: {quantization_level}")
    else:
        print("No quantization will be applied.")

    full_beir_dataset_name = f"beir/{beir_dataset_key}"
    
    table_name = get_table_name(beir_dataset_key)
    conn = None
    try:
        print(f"Connecting to DuckDB database: {db_file_path}")
        conn = duckdb.connect(database=db_file_path, read_only=False)
        
        print(f"Initializing table '{table_name}' for BEIR dataset '{full_beir_dataset_name}' in database '{db_file_path}'")
        init_table(conn, table_name, mrl, quantization_level)

        print(f"\n--- Starting Data Loading Phase for {full_beir_dataset_name} ---")
        load_data(conn, table_name, full_beir_dataset_name)

        print(f"\n--- Starting Vector Update Phase for {table_name} ---")
        update_vectors(conn, table_name, mrl, quantization_level, embedding_mode)

        print(f"\nProcessing complete for dataset {full_beir_dataset_name}.")

    except Exception as e:
        print(f"An error occurred during the process: {e}")
        # import traceback; traceback.print_exc() # Uncomment for detailed debugging
    finally:
        if conn:
            conn.close()
            print("DuckDB connection closed.")


if __name__ == "__main__":
    main()
