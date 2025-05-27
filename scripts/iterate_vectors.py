import os
import sys

# 将项目根目录添加到 sys.path
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)

from lib.dataset import init as init_dataset

def main():
    print("Initializing dataset connection...")
    # 初始化数据集连接，假设 'ms_marco_embed' 对应表 'ts_ms_marco_embed'
    # 如果数据集名称不同，请相应修改
    ds = init_dataset('ms_marco_embed')
    table_name = ds.get_table_name()
    print(f"Target table: {table_name}")

    # 分页查询以避免一次性加载过多数据
    batch_size = 1000  # 您可以根据需要调整批处理大小
    offset = 0
    total_processed = 0

    print(f"Iterating over 'vector' field in table '{table_name}'...")

    while True:
        query_sql = f"SELECT vector FROM {table_name} ORDER BY source_id LIMIT %s OFFSET %s"
        try:
            results = ds.query(query_sql, (batch_size, offset))
        except Exception as e:
            print(f"Error querying database: {e}")
            break

        if not results:
            print("No more results to process.")
            break

        for row_index, row in enumerate(results):
            vector = row.get('vector')
            if vector is not None:
                # 在这里处理 vector
                # 为了简单起见，我们只打印向量的类型和前几个元素（如果它是列表/元组）
                # print(f"Processing vector: {type(vector)}")
                # if isinstance(vector, (list, tuple)) and len(vector) > 0:
                #     print(f"  First few elements: {vector[:3]}")
                # else:
                #     print(f"  Vector data: {vector}")
                pass # 您可以在此处添加您的处理逻辑
            else:
                print(f"Row at offset {offset + row_index} has no 'vector' field or it is NULL.")
            total_processed += 1

        print(f"Processed {len(results)} rows in this batch. Total processed: {total_processed}")
        offset += batch_size

    print("Finished iterating through vectors.")

if __name__ == "__main__":
    main()
