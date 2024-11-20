from concurrent.futures import as_completed, ThreadPoolExecutor
from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient, utility
from queue import Queue
import csv
import hashlib
from bs4 import BeautifulSoup
import os
import requests
import sys
import json


def fieldId(name='id'):
    return FieldSchema(
        name=name, dtype=DataType.INT64, is_primary=True, auto_id=True
    )


def fieldVector(name, dim=2048):
    return FieldSchema(name=name, dtype=DataType.FLOAT_VECTOR, dim=dim)


def fieldVarchar(name, max_length=65535):
    return FieldSchema(name=name, dtype=DataType.VARCHAR, max_length=max_length)


def fieldInt64(name):
    return FieldSchema(name=name, dtype=DataType.INT64)


fields = [
    fieldId(),
    fieldVarchar('url'),
    fieldVarchar('hash', 64),
    fieldVarchar('filename'),
    fieldVarchar('title'),
    fieldVarchar('parsed_title'),
    fieldVarchar('description'),
    fieldVarchar('caption'),
    fieldVarchar('headings'),
    fieldVector('features'),
    fieldVarchar('page_title'),
    fieldInt64('page_id'),
    fieldVarchar('page_url'),
    fieldVarchar('wikitext'),
    fieldVector('vector', dim=768),
    fieldVarchar('origin_storage_id'),
    fieldVarchar('processed_storage_id'),
    FieldSchema(name='aspect_ratio', dtype=DataType.FLOAT)
]


SERVER_HOST = 'http://192.168.1.81:19530'
COLLECTION_NAME = 'wikipedia_featured'

schema = CollectionSchema(fields, description="Wikipedia featured images.")

index_params = MilvusClient.prepare_index_params()

index_params.add_index(
    field_name='vector',
    metric_type='COSINE',
    index_type='HNSW',
    params={'M': 16, 'efConstruction': 200}
)

index_params.add_index(
    field_name='features',
    metric_type='COSINE',
    index_type='HNSW',
    params={'M': 16, 'efConstruction': 200}
)

# Init Milvus client
client = MilvusClient(SERVER_HOST)

# Create the collection
client.create_collection(
    collection_name=COLLECTION_NAME,
    schema=schema,
    enable_dynamic_field=True,
)

client.create_index(COLLECTION_NAME, index_params)

# Load the collection
client.load_collection(COLLECTION_NAME)


# Count the number of entries in the collection
count = client.query(collection_name=COLLECTION_NAME,
                     output_fields=["*"], limit=1)

print(count)
