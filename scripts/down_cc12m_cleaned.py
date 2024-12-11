# @todo:
# - https://huggingface.co/datasets/opendiffusionai/cc12m-cleaned

from concurrent.futures import as_completed, ThreadPoolExecutor
from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient
from queue import Queue
import csv
import hashlib
import json
import os
import requests
import sys


def calculate_sha256(url):
    return hashlib.sha256(url.encode('utf-8')).hexdigest()


def download_file(url, filename, hash_value, timeout=(1, 3)):
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36'
    }
    global collection_name
    try:
        response = requests.get(
            url, stream=True, timeout=timeout, headers=headers)
        response.raise_for_status()  # Raise an HTTPError for bad responses (4xx and 5xx)
        # Create directory structure based on hash value
        dir1 = hash_value[:2]
        dir2 = hash_value[2:4]
        try_dir = os.path.join(
            '/Volumes/Ann/Datasets/download', 'cc12m', dir1, dir2
        )
        save_dir = os.path.join(
            '/Volumes/Ann/Datasets/download', collection_name, dir1, dir2
        )
        os.makedirs(save_dir, exist_ok=True)
        # Save file to the directory
        try_path = os.path.join(try_dir, filename)
        file_path = os.path.join(save_dir, filename)
        if os.path.exists(try_path):
            print(f"< {url} skipping, fetched from cache.")
            with open(try_path, 'rb') as src, open(file_path, 'wb') as dst:
                dst.write(src.read())
            return file_path
        with open(file_path, 'wb') as file:
            for chunk in response.iter_content(chunk_size=8192):
                file.write(chunk)
        return file_path
    except Exception as e:
        print(f"< {url} failed: {e}")
        return None


def hash_exists(hash_value):
    results = client.query(
        collection_name=collection_name,
        filter=f"hash == '{hash_value}'",
        output_fields=["hash"]
    )
    return len(results) > 0


def process_row(row):
    global count
    global download_count
    download_count += 1
    url = row['url']
    print(f"> [{download_count + count}] {url} started...")
    hash = calculate_sha256(url)
    filename = f'{hash}.jpg'
    description = row['caption_llava']
    description_short = row['caption_llava_short']
    # Skip if hash already exists
    if hash_exists(hash):
        print(f"< {url} skipping, already downloaded.")
        return None
    # Download the file and save it to the disk
    file_path = download_file(url, filename, hash)
    if file_path is None:
        return None
    data = [{
        "url": url, "hash": hash,
        "filename": filename,
        "description": description,
        "description_short": description_short
    }]
    # Insert the metadata into the collection
    client.insert(collection_name=collection_name, data=data)
    print(f"< {url} OK!")
    return url


# Create the collection
collection_name = "cc12m_cleaned"

# Init Milvus client
client = MilvusClient(os.path.join(
    '/Volumes/Ann/Datasets/meta', collection_name, f"{collection_name}.db"
))

# Define the schema for the collection
fields = [
    FieldSchema(name="id", dtype=DataType.INT64,
                is_primary=True, auto_id=True),
    FieldSchema(name="url", dtype=DataType.VARCHAR, max_length=500),
    FieldSchema(name="hash", dtype=DataType.VARCHAR, max_length=64),
    FieldSchema(name="filename", dtype=DataType.VARCHAR, max_length=255),
    FieldSchema(name="description", dtype=DataType.VARCHAR, max_length=1024),
    FieldSchema(name="description_short",
                dtype=DataType.VARCHAR, max_length=1024),

]
schema = CollectionSchema(
    fields, description="Collection to store image metadata"
)

# Create the collection
client.create_collection(collection_name=collection_name, schema=schema)

# Count the number of entries in the collection
count = client.query(collection_name=collection_name,
                     output_fields=["count(*)"])[0]["count(*)"]

count = 6485000
# count = 1

# Finished
print(f"{count} jobs already finished, continue...")

download_count, parallel = 0, 500

queue = Queue()

with open(os.path.join(
    '/Volumes/Ann/Datasets/meta', collection_name, 'meta.jsonl'
), encoding='utf-8') as file:
    reader = csv.reader(file, delimiter='\t')
    i = 0
    for row in reader:
        i += 1
        if i <= count:
            continue
        print(f'Loading: {i}')
        # decode json
        row = json.loads(row[0])
        queue.put(row)

# Use ThreadPoolExecutor to download files in parallel
with ThreadPoolExecutor(max_workers=parallel) as executor:
    futures = []
    while not queue.empty() or futures:
        while len(futures) < parallel and not queue.empty():
            row = queue.get()
            futures.append(executor.submit(process_row, row))
        for future in as_completed(futures):
            futures.remove(future)
            result = future.result()
            # if result is not None:
            #     if download_count > 100:
            #         sys.exit()

count = client.query(collection_name=collection_name,
                     output_fields=["count(*)"])[0]["count(*)"]

print(f"Total job finished: {download_count}")
