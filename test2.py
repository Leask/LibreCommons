from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient

# 初始化 Milvus 客户端
client = MilvusClient("test_2.db")

# 定义字段
fields = [
    FieldSchema(name="id", dtype=DataType.INT64,
                description='url hashed int64', is_primary=True, auto_id=False),
    FieldSchema(name="filename", dtype=DataType.VARCHAR,
                description='filename', max_length=1024)
]

# 创建集合模式
schema = CollectionSchema(
    fields, description="Collection to store image metadata")

# 创建集合
collection_name = "example_collection"
client.create_collection(collection_name=collection_name, schema=schema)

# 创建索引
indexes = [{
    "field_name": "id",
}, {
    "field_name": "filename",
}]

client.create_index(
    collection_name,
    indexes
)
