# from lib.embedding import BATCH_SIZE, encode
# from lib.preprocess import process
# from lib.utilitas import write_image
from dataset import get_ext

ext = get_ext('vintage-450k')

# res = ext.query(
#     filter='id >= 0',
#     output_fields=["*"],
#     limit=10
# )

res = ext.query(
    filter="hash == 'b5c17a2a370eee0261c91e3bf0729837ac6d3c214abbe37072e27ffe8b8bf322'",
    output_fields=["id", "hash", "origin_storage_id", "processed_storage_id"],
    limit=10
)

print(res)
