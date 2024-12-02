from lib.embedding import BATCH_SIZE, encode
# from lib.preprocess import process
from lib.utilitas import write_image
from pkg.ext_wikift import client, COLLECTION_NAME
from pkg.data_wiki import BASE_DIR, DATA_SET, get_folders, work
import os

res = client.query(
    collection_name=COLLECTION_NAME,
    expr='id >= 0',
    output_fields=["*"],
    limit=10
)

print(res)
