# @todo:
# - https://huggingface.co/datasets/opendiffusionai/cc12m-cleaned

from concurrent.futures import as_completed, ThreadPoolExecutor
from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient
from queue import Queue
import csv
import hashlib
from bs4 import BeautifulSoup
import os
import requests
import sys
import json


def calculate_sha256(url):
    return hashlib.sha256(url.encode('utf-8')).hexdigest()


def download_file(url, filename, hash_value, timeout=(1, 180)):
    global collection_name
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36'
    }
    try:
        response = requests.get(
            url, stream=True, timeout=timeout, headers=headers)
        response.raise_for_status()  # Raise an HTTPError for bad responses (4xx and 5xx)
        # demo heml
        # ...
        # <meta property="og:image" content="https://upload.wikimedia.org/wikipedia/commons/f/f8/Cheilopogon_melanurusPCCA20070623-3956B.jpg">
        # <meta property="og:image:width" content="1200">
        # <meta property="og:image:height" content="907">
        # <meta property="og:image" content="https://upload.wikimedia.org/wikipedia/commons/f/f8/Cheilopogon_melanurusPCCA20070623-3956B.jpg">
        # <meta property="og:image:width" content="800">
        # <meta property="og:image:height" content="605">
        # <meta property="og:image:width" content="640">
        # <meta property="og:image:height" content="484">
        # ...
        # Parse HTML content
        soup = BeautifulSoup(response.content, 'html.parser')

        # Find all og:image meta tags and their corresponding width/height
        images = []
        for meta in soup.find_all('meta', property='og:image'):
            img_url = meta.get('content')
            width = meta.find_next('meta', property='og:image:width')
            height = meta.find_next('meta', property='og:image:height')

            if width and height:
                width = int(width.get('content'))
                height = int(height.get('content'))
                area = width * height
                images.append((area, img_url))

        # Get the URL with largest dimensions
        if images:
            largest_image_url = max(images)[1]
            print(f"Found largest image: {largest_image_url}")

            # Download the largest image
            img_response = requests.get(
                largest_image_url, stream=True, timeout=timeout, headers=headers)
            img_response.raise_for_status()

            # Create directory structure based on hash value
            dir1 = hash_value[:2]
            dir2 = hash_value[2:4]
            save_dir = os.path.join('download', collection_name, dir1, dir2)
            os.makedirs(save_dir, exist_ok=True)

            # Save file to the directory
            file_path = os.path.join(save_dir, filename)

            with open(file_path, 'wb') as file:
                for chunk in img_response.iter_content(chunk_size=8192):
                    file.write(chunk)
            return file_path
        else:
            raise Exception("Not able to match image meta tags!")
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
    wiki = json.loads(json.load(open(
        os.path.join(collection_name, row, 'text.json')
    )))
    metas = json.loads(json.load(open(
        os.path.join(collection_name, row, 'img', 'meta.json')
    )))
    for meta in metas['img_meta']:
        process_raw(meta, wiki)


def process_raw(meta, wiki):
    global count
    global download_count
    download_count += 1
    url = meta['url']
    print(f"> [{download_count + count}] {url} started...")
    hash = calculate_sha256(url)
    filename = f'{hash}.jpg'
    # Skip if hash already exists
    if hash_exists(hash):
        print(f"< {url} skipping, already downloaded.")
        return None
    title = meta.get('title', '')
    parsed_title = meta.get('parsed_title', '')
    description = meta.get('description', '')
    caption = meta.get('caption', '')
    headings = json.dumps(meta.get('headings', ''), ensure_ascii=False)
    features = [float(f) for f in meta['features']]  # 将字符串数组转换为 float 数组
    page_title = wiki['title']
    page_id = wiki['id']
    page_url = wiki['url']
    wikitext = wiki['wikitext']
    # Download the file and save it to the disk
    file_path = download_file(url, filename, hash)
    if file_path is None:
        return None
    data = [{
        "url": url,
        "hash": hash,
        "filename": filename,
        "title": title,
        "parsed_title": parsed_title,
        "description": description,
        "caption": caption,
        "headings": headings,
        "features": features,
        "page_title": page_title,
        "page_id": page_id,
        "page_url": page_url,
        "wikitext": wikitext,
    }]
    # Insert the metadata into the collection
    client.insert(collection_name=collection_name, data=data)
    print(f"< {url} OK!")
    return url


# Create the collection
collection_name = "wiki_ft"

# Init Milvus client
client = MilvusClient(f"{collection_name}.db")

# Define the schema for the collection
fields = [
    FieldSchema(name="id", dtype=DataType.INT64,
                is_primary=True, auto_id=True),
    FieldSchema(name="url", dtype=DataType.VARCHAR, max_length=5120),
    FieldSchema(name="hash", dtype=DataType.VARCHAR, max_length=64),
    FieldSchema(name="filename", dtype=DataType.VARCHAR, max_length=1024),
    FieldSchema(name="title", dtype=DataType.VARCHAR, max_length=5120),
    FieldSchema(name="parsed_title", dtype=DataType.VARCHAR, max_length=5120),
    FieldSchema(name="description", dtype=DataType.VARCHAR, max_length=65535),
    FieldSchema(name="caption", dtype=DataType.VARCHAR, max_length=65535),
    FieldSchema(name="headings", dtype=DataType.VARCHAR, max_length=65535),
    FieldSchema(name="features", dtype=DataType.FLOAT_VECTOR, dim=2048),
    FieldSchema(name="page_title", dtype=DataType.VARCHAR, max_length=5120),
    FieldSchema(name="page_id", dtype=DataType.INT64),
    FieldSchema(name="page_url", dtype=DataType.VARCHAR, max_length=5120),
    FieldSchema(name="wikitext", dtype=DataType.VARCHAR, max_length=65535),
]
schema = CollectionSchema(
    fields, description="Collection to store image metadata"
)

# Create the collection
client.create_collection(collection_name=collection_name, schema=schema)

# Count the number of entries in the collection
count = client.query(collection_name=collection_name,
                     output_fields=["count(*)"])[0]["count(*)"]

# results = client.query(
#     collection_name=collection_name,
#     output_fields=["*"],
#     limit=100
# )

# for result in results:
#     print(result)

# count = 3160000
# count = 1

#   title: '4 Minutes',
#   id: 14744091,
#   url: 'https://en.wikipedia.org/wiki/4_Minutes',
#   wikitext: '',
# {
#     img_meta: [
#         {
# filename: '7ca0395cfd431a52611c3c286ba66d5b.jpg',
# title: '4Minutes2009.jpg',
# url: 'https://en.wikipedia.org/wiki/File%3A4Minutes2009.jpg',
#             description: 'English: Picture of the concert',
#             caption: 'Madonna performing "4 Minutes" during the Sticky & Sweet Tour; Timberlake can be seen on the backdrop screens.',
#             headings: [Array],
#             features: [Array],
#             parsed_title: '4 minutes 2009'
#         },
#         {
#             filename: '03f6523ab59307982d59129939c14415.jpg',
#             title: 'Akai MPC3000.jpg',
#             url: 'https://en.wikipedia.org/wiki/File%3AAkai_MPC3000.jpg',
#             description: "Akai MPC3000Shawn Rudiman's Studio, Pittsburgh, PA",
#             caption: 'An Akai MPC3000 was used for recording the song',
#             headings: [Array],
#             features: [Array],
#             parsed_title: 'akai mpc 3000'
#         }
#     ]
# }

# Finished
print(f"{count} jobs already finished, continue...")

# count = max(count - 100, 0)
count = 0

download_count, parallel = 0, 3

queue = Queue()

folders = os.listdir(collection_name)

i = 0
for folder in folders:
    if folder == '.DS_Store':
        continue
    i += 1
    if i <= count:
        continue
    print(f'Loading: {folder}')
    queue.put(folder)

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
