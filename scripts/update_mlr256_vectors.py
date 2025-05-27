import os
import sys
import torch
import time
import argparse
#project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
#sys.path.insert(0, project_root)
#from sklearn.preprocessing import normalize

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)

from lib.dataset import init as init_dataset
from lib.psql import batch_insert

def main():
    parser = argparse.ArgumentParser(description="Update mlr256 vectors based on ID prefix.")
    parser.add_argument("id_prefix", type=str, help="The prefix of the ID to filter records (e.g., '0', 'a').")
    args = parser.parse_args()

    print("Initializing dataset connection...")
    ds = init_dataset('ms_marco_embed')
    table_name = ds.get_table_name()
    print(f"Target table: {table_name}")

    batch_size = 5000
    offset = 0
    total_processed = 0

    print(f"Iterating over 'vector' field in table '{table_name}'...")

    while True:
        query_sql = f"SELECT id, vector FROM {table_name} where vector_mrl_2 is NULL and left(id::text, 1) = %s LIMIT 5000;"
        try:
            results = ds.query(query_sql, (args.id_prefix,))
        except Exception as e:
            print(f"Error querying database: {e}")
            break

        if not results:
            print("No more results to process.")
            break

        varray = []
        idarray = []
        for row_index, row in enumerate(results):
            id = row.get('id')
            vector = row.get('vector')
            if vector is not None:
                v = vector.to_list()
                varray.append(v)
                idarray.append(id)
            else:
                print(f"Row at offset {offset + row_index} has no 'vector' field or it is NULL.")
            total_processed += 1

        embeddings = torch.tensor(varray)
        embeddings_256 = embeddings[:, :256]
        normalized_embeddings_256 = torch.nn.functional.normalize(embeddings_256, p=2, dim=1)

        records = []
        update_query = f"""UPDATE ts_ms_marco_embed SET vector_mrl_2= %s WHERE id = %s"""
        for idx, id_val in enumerate(idarray): # Renamed id to id_val to avoid conflict with built-in id
            vector = normalized_embeddings_256[idx]
            records.append((vector.cpu().numpy().tolist(), id_val)) # Convert numpy array to list for psycopg2
        
        # update into vector_mrl_2
        if records:
            try:
                start_time = time.time()
                batch_insert(sql=update_query, values=records)
                end_time = time.time()
                offset = end_time - start_time
                print(f"Successfully updated {len(records)} records in this batch, time: ", offset )
            except Exception as e:
                print(f"Error during batch update: {e}")
 
        print(f"Processed {len(results)} rows in this batch. Total processed: {total_processed}")
        offset += batch_size

    print("Finished iterating through vectors.")

if __name__ == "__main__":
    main()
