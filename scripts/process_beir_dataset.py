import os
import sys
import ir_datasets
import torch
import time
import argparse
import numpy as np

# Setup project root
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)

# Imports from lib
from lib.dataset import init_benchmark
from lib.text import encode as encode_text
from lib.psql import batch_insert

colbert_model = None

def load_data(ds, beir_dataset_name):
    """
    Loads data from the specified BEIR dataset and inserts it into the database.
    """
    print(f"Loading BEIR dataset: {beir_dataset_name}")
    try:
        dataset = ir_datasets.load(beir_dataset_name)
    except Exception as e:
        print(f"Error loading BEIR dataset {beir_dataset_name}: {e}")
        return

    tablename = ds.get_table_name_benchmark()
    print(f"Target table for loading: {tablename}")

    docs_to_insert = []
    for doc in dataset.docs_iter():
        title = getattr(doc, 'title', "")
        url = getattr(doc, 'url', "")
        text = getattr(doc, 'text', "")
        # Using doc.doc_id as chunk_index and doc.text as chunk_text
        if text != "":
            docs_to_insert.append({'title': title, 'url': url, 'chunk_index': doc.doc_id, 'chunk_text': text})

    if not docs_to_insert:
        print("No documents found in the dataset to load.")
        return

    print(f"Attempting to insert {len(docs_to_insert)} documents into {tablename}...")
    inserted_count = 0
    skipped_count = 0
    for doc_data in docs_to_insert:
        try:
            # Assuming chunk_index should be unique for a given dataset.
            # ON CONFLICT requires a unique constraint or PK on chunk_index.
            # If not, this might error or not behave as expected.
            # ds.query returns the cursor, result = ds.query(...); result.rowcount
            result = ds.execute(
                f'INSERT INTO {tablename} (title, url, chunk_index, chunk_text) VALUES (%s, %s, %s, %s)',
                (doc_data['title'], doc_data['url'], doc_data['chunk_index'], doc_data['chunk_text'])
            )
            if result and result.rowcount > 0:
                inserted_count += 1
            else:
                skipped_count +=1
        except Exception as e:
            print(f"Error inserting doc_id {doc_data['chunk_index']}: {e}")
            skipped_count += 1
    
    print(f"Finished loading data: {inserted_count} documents inserted, {skipped_count} documents skipped (e.g., due to conflict or error).")


def update_vectors(ds):
    """
    Generates embeddings for records in the table where vector_1 is NULL and updates them.
    """
    tablename = ds.get_table_name_benchmark()
    print(f"Starting vector update process for table: {tablename}")

    batch_fetch_size = 1000  # How many records to fetch from DB at a time
    total_processed_records = 0
    total_updated_records = 0

    while True:
        query_sql = f"SELECT id, chunk_text FROM {tablename} WHERE vector_1 IS NULL LIMIT {batch_fetch_size};"
        try:
            results = ds.query(query_sql)
        except Exception as e:
            print(f"Error querying database for records to update: {e}")
            break

        if not results:
            print("No more records to process for vector generation.")
            break
        
        current_batch_size = len(results)
        total_processed_records += current_batch_size
        print(f"Processing a batch of {current_batch_size} records for vector generation...")

        records_to_update = []
        update_query = f"""UPDATE {tablename} SET vector_1=%s, vector_2=%s, vector_3=%s WHERE id = %s"""

        for row_index, row in enumerate(results):
            id_val = row.get('id')
            chunk_text = row.get('chunk_text')

            if chunk_text is None or not chunk_text.strip():
                print(f"Skipping record ID {id_val} due to empty or missing chunk_text.")
                continue

            try:
                # encode_text expects a list of texts and returns a list of embeddings
                emb_list = encode_text([chunk_text], query=False, mrl=0)
                if not emb_list or not emb_list[0]:
                    print(f"Failed to generate embedding for ID {id_val}. Skipping.")
                    continue
                
                full_embedding = emb_list[0]
                embtensor = torch.tensor([full_embedding]) # Wrap in list to make it 2D for tensor operations

                # Generate 256-dim normalized embedding
                embeddings_256 = embtensor[:, :256]
                normalized_embeddings_256 = torch.nn.functional.normalize(embeddings_256, p=2, dim=1).cpu().numpy().tolist()[0]
                
                # Generate 128-dim normalized embedding
                embeddings_128 = embtensor[:, :128]
                normalized_embeddings_128 = torch.nn.functional.normalize(embeddings_128, p=2, dim=1).cpu().numpy().tolist()[0]
                
                records_to_update.append((full_embedding, normalized_embeddings_256, normalized_embeddings_128, id_val))
            except Exception as e:
                print(f"Error encoding text or preparing embeddings for ID {id_val}: {e}")

        if records_to_update:
            try:
                start_time = time.time()
                batch_insert(sql=update_query, values=records_to_update) # batch_insert is from lib.psql
                duration = time.time() - start_time
                total_updated_records += len(records_to_update)
                print(f"Successfully updated vectors for {len(records_to_update)} records in this batch. Time: {duration:.2f}s")
            except Exception as e:
                print(f"Error during batch vector update: {e}")
        else:
            if current_batch_size > 0 :
                 print(f"No records in the current batch of {current_batch_size} required an update or could be processed.")


    print(f"Finished updating vectors. Total records fetched for processing: {total_processed_records}. Total records updated with vectors: {total_updated_records}.")


def update_multi_vectors(ds):
    """
    Generates embeddings for records in the table where vector_1 is NULL and updates them.
    """

    global colbert_model

    if not colbert_model:
        from pylate import models
        colbert_model = models.ColBERT(
                model_name_or_path="/data1/models/Reason-ModernColBERT/",
        )
        colbert_model.to("cuda")
    print(colbert_model)

    tablename = ds.get_table_name_benchmark()
    print(f"Starting vector update process for table: {tablename}")

    batch_fetch_size = 1000  # How many records to fetch from DB at a time
    total_processed_records = 0
    total_updated_records = 0

    while True:
        query_sql = f"SELECT id, chunk_text FROM {tablename} WHERE vector_1 IS NULL LIMIT {batch_fetch_size};"
        try:
            results = ds.query(query_sql)
        except Exception as e:
            print(f"Error querying database for records to update: {e}")
            break

        if not results:
            print("No more records to process for vector generation.")
            break
        
        current_batch_size = len(results)
        total_processed_records += current_batch_size
        print(f"Processing a batch of {current_batch_size} records for vector generation...")

        records_to_update = []
        update_query = f"""UPDATE {tablename} SET vector_1=%s WHERE id = %s"""

        for row_index, row in enumerate(results):
            id_val = row.get('id')
            chunk_text = row.get('chunk_text')

            if chunk_text is None or not chunk_text.strip():
                print(f"Skipping record ID {id_val} due to empty or missing chunk_text.")
                continue

            try:

                emb = colbert_model.encode(chunk_text, is_query=False)
                emb = emb.astype(np.float16)
                print(emb.shape)
                emb_array = []
                for npitem in emb:
                    emb_array.append(npitem)

                # encode_text expects a list of texts and returns a list of embeddings
                #emb_list = encode_text([chunk_text], query=False, mrl=0)
                #if not emb_list or not emb_list[0]:
                #    print(f"Failed to generate embedding for ID {id_val}. Skipping.")
                #    continue
                #full_embedding = emb_list[0]
                #embtensor = torch.tensor([full_embedding]) # Wrap in list to make it 2D for tensor operations

                records_to_update.append((emb_array, id_val))
            except Exception as e:
                print(f"Error encoding text or preparing embeddings for ID {id_val}: {e}")

        if records_to_update:
            try:
                start_time = time.time()
                batch_insert(sql=update_query, values=records_to_update) # batch_insert is from lib.psql
                duration = time.time() - start_time
                total_updated_records += len(records_to_update)
                print(f"Successfully updated vectors for {len(records_to_update)} records in this batch. Time: {duration:.2f}s")
            except Exception as e:
                print(f"Error during batch vector update: {e}")
        else:
            if current_batch_size > 0 :
                 print(f"No records in the current batch of {current_batch_size} required an update or could be processed.")


    print(f"Finished updating vectors. Total records fetched for processing: {total_processed_records}. Total records updated with vectors: {total_updated_records}.")


def main():
    parser = argparse.ArgumentParser(description="Load a BEIR dataset into PostgreSQL and generate text embeddings.")
    parser.add_argument("beir_dataset_name", type=str, 
                        help="Name of the BEIR dataset to process (e.g., 'nfcorpus', 'scifact'). Do not include 'beir/' prefix.")
    parser.add_argument("--use-multi-vectors", action="store_true",
                        help="Use multi-vector embeddings instead of single vector embeddings.")
    args = parser.parse_args()

    full_beir_dataset_name = f"beir/{args.beir_dataset_name}"
    
    # Sanitize dataset name for use as an internal key (e.g. replace '/' with '_')
    # This key is used by init_benchmark, often forming part of the table name.
    internal_dataset_key = args.beir_dataset_name.replace('/', '_').replace('-', '_') + "_embed"

    print(f"Initializing dataset connection for internal key: {internal_dataset_key}")
    try:
        # init_benchmark should handle table creation/verification.
        if args.use_multi_vectors:
            ds = init_benchmark(internal_dataset_key, db_type="multi_vec")
        else:
            ds = init_benchmark(internal_dataset_key)

        # Ensure the table exists and necessary extensions like vector are enabled.
        # ds.ensure_vector_extension() # This might be called within init_benchmark or globally.
                                   # Assuming init_benchmark handles necessary setup.
    except Exception as e:
        print(f"Failed to initialize dataset connection for {internal_dataset_key}: {e}")
        return

    # Step 1: Load data from BEIR dataset and insert into the database
    print(f"\n--- Starting Data Loading Phase for {full_beir_dataset_name} ---")
    #load_data(ds, full_beir_dataset_name)

    # Step 2: Generate embeddings and update the database table
    print(f"\n--- Starting Vector Update Phase for {internal_dataset_key} ---")
    if args.use_multi_vectors:
        print("Using multi-vector update process.")
        update_multi_vectors(ds)
    else:
        print("Using single-vector update process.")
        update_vectors(ds)

    print(f"\nProcessing complete for dataset {full_beir_dataset_name}.")


if __name__ == "__main__":
    main()
