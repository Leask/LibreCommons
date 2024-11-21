from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient, \
    utility


HNSW_PARAMS = {'M': 16, 'efConstruction': 200}

prepare_index_params = MilvusClient.prepare_index_params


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


def connect(host):
    return MilvusClient(host)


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
