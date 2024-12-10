from lib.utilitas import sha256
from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient, \
    utility
import os


HNSW_PARAMS = {'M': 16, 'efConstruction': 200}
SERVER_HOST = os.getenv('MILVUS_ENDPOINT')

prepare_index_params = MilvusClient.prepare_index_params
client = None


def FieldId(name='id'):
    return FieldSchema(
        name=name, dtype=DataType.INT64, is_primary=True, auto_id=True
    )


def FieldVector(name, dim=2048):
    return FieldSchema(name=name, dtype=DataType.FLOAT_VECTOR, dim=dim)


def FieldVarchar(name, max_length=65535):
    return FieldSchema(name=name, dtype=DataType.VARCHAR, max_length=max_length)


def FieldInt64(name):
    return FieldSchema(name=name, dtype=DataType.INT64)


def FieldFloat(name):
    return FieldSchema(name=name, dtype=DataType.FLOAT)


def connect(host=SERVER_HOST):
    return MilvusClient(host)


def init(collection_name, fields, description='', indexes=[]):
    global client

    def insert(data):
        if type(data) is not list:
            data = [data]
        return client.insert(collection_name=collection_name, data=data)

    def upsert(data):
        if type(data) is not list:
            data = [data]
        return client.upsert(collection_name=collection_name, data=data)

    def query(**kwargs):
        return client.query(collection_name, **kwargs)

    def get(**kwargs):
        return client.query(collection_name, **kwargs)

    def hash_exists(hash):
        res = query(filter=f"hash == '{hash}'", output_fields=["hash"])
        return len(res) > 0

    def get_unprocessed(limit=10, offset=0):
        return query(
            filter=f"processed_storage_id == '' and id > {offset}",
            output_fields=[],
            sort_field='id',
            sort_order='ASC',
            limit=limit
        )

    def url_exists(url):
        return hash_exists(sha256(url))

    if not client:
        client = connect(SERVER_HOST)
    if not client.has_collection(collection_name):
        schema = CollectionSchema(fields, description=description)
        client.create_collection(
            collection_name=collection_name,
            schema=schema,
            enable_dynamic_field=True,
        )
    if len(indexes) > 0:
        index_params = prepare_index_params()
        for index in indexes:
            index_params.add_index(
                field_name=index['field'],
                metric_type=index['metric'],
                index_type=index['type'],
                params=HNSW_PARAMS if index.get('params') is None
                else index['params'],
            )
        client.create_index(collection_name, index_params)
    client.load_collection(collection_name)
    return {
        'client': client,
        'get_unprocessed': get_unprocessed,
        'hash_exists': hash_exists,
        'insert': insert,
        'query': query,
        'upsert': upsert,
        'url_exists': url_exists,
    }


__all__ = [
    'CollectionSchema',
    'connect',
    'DataType',
    'FieldFloat',
    'FieldId',
    'FieldInt64',
    'FieldSchema',
    'FieldVarchar',
    'FieldVector',
    'HNSW_PARAMS',
    'MilvusClient',
    'prepare_index_params',
    'utility',
]
