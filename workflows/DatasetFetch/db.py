from lib.milvus import CollectionSchema, connect, FieldId, FieldVarchar, \
    FieldVector, FieldInt64, FieldFloat, HNSW_PARAMS, prepare_index_params

fields = [
    FieldId(),
    FieldVarchar('url'),
    FieldVarchar('origin_hash', 8),
    FieldVarchar('hash', 64),
    FieldVarchar('caption'),
    FieldVector('vector', dim=768),
    FieldInt64('origin_width'),
    FieldInt64('origin_height'),
    FieldVarchar('origin_storage_id'),
    FieldVarchar('processed_storage_id'),
    FieldInt64('processed_width'),
    FieldInt64('processed_height'),
    FieldFloat('aspect_ratio')
]


SERVER_HOST = 'http://192.168.1.81:19530'
COLLECTION_NAME = 'vintage_450k'

schema = CollectionSchema(fields, description="Vintage_450k images.")

index_params = prepare_index_params()

index_params.add_index(
    field_name='vector',
    metric_type='COSINE',
    index_type='HNSW',
    params=HNSW_PARAMS
)

# Init Milvus client
client = connect(SERVER_HOST)

# check if the collection exists
# Create the collection
if not client.has_collection(COLLECTION_NAME):
    client.create_collection(
        collection_name=COLLECTION_NAME,
        schema=schema,
        enable_dynamic_field=True,
    )

client.create_index(COLLECTION_NAME, index_params)

# Load the collection
client.load_collection(COLLECTION_NAME)

__all__ = [
    'client',
    'COLLECTION_NAME'
]
