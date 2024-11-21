from pkg.wiki_data import get_folders, work

# from concurrent.futures import as_completed, ThreadPoolExecutor
# from pkg.db_wikift import client, COLLECTION_NAME
# from queue import Queue
# import csv
# import hashlib
# import json
# import os
# import requests
# import sys


# Count the number of entries in the collection
# count = client.query(collection_name=COLLECTION_NAME,
#                      output_fields=["*"], limit=1)
# print(count)

def processor(meta):
    print(meta)


work(processor)
# get_folders()
