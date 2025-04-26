import os,sys
import csv
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
from lib.meta import parse_tube_parquet
from lib.dataset import init
from lib.text import encode

ds = init('ms_marco_embed')


def load():
    file_path = '/data1/datasets/msmarco_collection/collection.tsv'
    limit = 8841824
    start = 97669
    cur = 0
    with open(file_path) as file:
        tsv_file = csv.reader(file, delimiter="\t")
        # printing data line by line
        for line in tsv_file:
            doc_id = line[0]
            content = line[1]
            if cur < limit:
                print('Loading:', cur, doc_id, content)
                if cur >= start:
                    ds.query(f'INSERT INTO {ds.get_table_name()} (source_id, chunk_index, chunk_text) VALUES (%s, %s, %s)', (
                    doc_id, 0, content
                    ))
                cur += 1
            else:
                break
    #data = parse_tube_parquet(file_path)
    #limit = 1000
    #res = []
    #ds.query(f'TRUNCATE TABLE {ds.get_table_name()}')
    #return res

if __name__ == '__main__':
    load()
