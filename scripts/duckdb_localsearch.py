import duckdb
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
import random

# --- 0. 配置与初始化 ---
DB_FILE = 'my_text_chunks.duckdb'

print(f"连接到 DuckDB 数据库: {DB_FILE}")
conn = duckdb.connect(database=DB_FILE, read_only=False)

# --- 1. 定义数据库 Schema (创建表) ---
# 定义我们存储文本段落的表结构
# chunk_id 作为主键，方便管理。
# tags 字段类型为 ARRAY[TEXT]，vector 字段类型为 FLOAT[]
CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS text_chunks (
    chunk_id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    chunk_text TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    tags TEXT[] NOT NULL,  -- 存储标签数组，例如 ['cs', 'go', 'paper']
    vector FLOAT[] NOT NULL -- 存储128维浮点向量
);
"""

print("\n创建或连接表 'text_chunks'...")
conn.execute(CREATE_TABLE_SQL)
print("表 'text_chunks' 准备就绪。")

# --- 2. 准备模拟数据 ---
# 生成一些模拟数据来填充数据库
def generate_mock_data(num_records):
    data = []
    base_urls = ["https://example.com/doc", "https://blog.dev/article", "https://research.ai/paper"]
    titles = ["Introduction to AI", "Deep Learning Basics", "Quantum Computing Overview", 
              "Go Language Fundamentals", "Advanced C++ Techniques", "Database Design Principles"]
    
    # 定义标签层级（用于方法一的扁平化处理）
    # 例如：如果一个文档是 'go'，它也应该被打上 'cs' 的标签
    tag_hierarchy_map = {
        'go': ['cs', 'go'],
        'paper': ['cs', 'paper'], # 假设 'paper' 总是伴随 'cs'
        'cpp': ['cs', 'cpp'],
        'database': ['software', 'database'],
        'vector-db': ['software', 'database', 'vector-db'],
        'ml': ['ai', 'ml'],
        'nlp': ['ai', 'ml', 'nlp'],
        'cv': ['ai', 'ml', 'cv'],
        'theory': ['cs', 'theory']
    }
    
    # 基础标签，不包含任何父子关系
    base_tags = ['cs', 'go', 'paper', 'cpp', 'ai', 'ml', 'nlp', 'cv', 'software', 'database', 'vector-db', 'theory', 'note']

    for i in range(num_records):
        url = f"{random.choice(base_urls)}/{i+1}"
        title = random.choice(titles)
        chunk_index = random.randint(0, 5) # 每个文档有多个chunk
        chunk_text = f"This is chunk {chunk_index} of {title} from {url}. It contains some random text content generated for demonstration purposes. Lorem ipsum dolor sit amet, consectetur adipiscing elit."
        
        # 随机选择1-3个基础标签
        selected_base_tags = random.sample(base_tags, k=random.randint(1, 3))
        
        # 根据层级映射添加父标签
        final_tags_set = set()
        for tag in selected_base_tags:
            if tag in tag_hierarchy_map:
                final_tags_set.update(tag_hierarchy_map[tag])
            else:
                final_tags_set.add(tag)
        tags = sorted(list(final_tags_set)) # 确保顺序一致，方便查看

        # 生成128维的FP32向量
        vector = np.random.rand(128).astype(np.float32).tolist() 
        
        created_at = datetime.now() - timedelta(days=random.randint(0, 365))
        updated_at = created_at + timedelta(hours=random.randint(0, 24))

        data.append({
            'chunk_id': i,
            'url': url,
            'title': title,
            'chunk_index': chunk_index,
            'chunk_text': chunk_text,
            'created_at': created_at,
            'updated_at': updated_at,
            'tags': tags,
            'vector': vector
        })
    return data

NUM_RECORDS = 100
print(f"\n生成 {NUM_RECORDS} 条模拟数据...")
mock_data = generate_mock_data(NUM_RECORDS)
mock_df = pd.DataFrame(mock_data)
print("模拟数据生成完毕。")

# --- 3. 导入数据 ---
# 最简单高效的方式是使用 pandas DataFrame 的 to_sql 方法，或者直接执行 INSERT
# 对于DuckDB，直接从DataFrame加载数据非常高效

print("\n开始导入数据到 'text_chunks' 表...")
# 注意：DuckDB 的 to_sql 默认行为是创建表，如果表已存在会报错。
# 我们可以先检查表是否为空，如果为空则插入。
current_count = conn.execute("SELECT COUNT(*) FROM text_chunks;").fetchone()
if current_count[0] == 0:
    # 写入数据。if_exists='append' 是为了处理多次运行脚本的情况。
    # index=False 表示不将DataFrame的索引作为数据库的一列。
    mock_df.to_sql('text_chunks', conn, if_exists='append', index=False)
    print(f"成功导入 {NUM_RECORDS} 条数据。")
else:
    print(f"表 'text_chunks' 已有 {current_count} 条数据，跳过导入。")

# --- 4. 查询数据 ---

print("\n--- 查询数据示例 ---")

# 4.1. 查询所有数据 (前5条)
print("\n所有数据 (前5条):")
result_all = conn.execute("SELECT * FROM text_chunks LIMIT 5;").fetchdf()
print(result_all)

# 4.2. 按URL和chunk_index过滤
print("\n按 URL 和 chunk_index 过滤 (URL 包含 'doc' 且 chunk_index 为 0):")
result_filter_url_idx = conn.execute("SELECT url, title, chunk_index, chunk_text FROM text_chunks WHERE url LIKE '%doc%' AND chunk_index = 0 LIMIT 3;").fetchdf()
print(result_filter_url_idx)

# 4.3. 按标签过滤 (单个标签)
# 使用 ARRAY_CONTAINS 函数检查标签数组中是否包含某个元素
print("\n按单个标签过滤 (包含 'cs' 标签):")
result_filter_tag_cs = conn.execute("SELECT url, title, tags FROM text_chunks WHERE ARRAY_CONTAINS(tags, 'cs') LIMIT 5;").fetchdf()
print(result_filter_tag_cs)

# 4.4. 按标签过滤 (多个标签 - AND关系)
print("\n按多个标签过滤 (同时包含 'cs' 和 'go' 标签):")
result_filter_tag_cs_go = conn.execute("SELECT url, title, tags FROM text_chunks WHERE ARRAY_CONTAINS(tags, 'cs') AND ARRAY_CONTAINS(tags, 'go') LIMIT 5;").fetchdf()
print(result_filter_tag_cs_go)

# 4.5. 按标签过滤 (多个标签 - OR关系)
print("\n按多个标签过滤 (包含 'cpp' 或 'ai' 标签):")
result_filter_tag_cpp_ai = conn.execute("SELECT url, title, tags FROM text_chunks WHERE ARRAY_CONTAINS(tags, 'cpp') OR ARRAY_CONTAINS(tags, 'ai') LIMIT 5;").fetchdf()
print(result_filter_tag_cpp_ai)

# 4.6. 查询具有特定标签的文档数量
print("\n统计包含 'cs' 标签的文档数量:")
count_cs = conn.execute("SELECT COUNT(*) FROM text_chunks WHERE ARRAY_CONTAINS(tags, 'cs');").fetchall()
print(f"共有 {count_cs} 篇文档包含 'cs' 标签。")

# 4.7. 查询向量维度 (确认存储正确)
print("\n查询第一个向量的维度 (应为128):")
vector_dim_check = conn.execute("SELECT len(vector) FROM text_chunks LIMIT 10;").fetchone()
print(f"第一个向量的维度是: {vector_dim_check[0]}")

# --- 5. 更新数据 ---
print("\n--- 更新数据示例 ---")

# 5.1. 更新一个文档的标题
#update_chunk_id = 0
#new_title = "Updated Introduction to AI Concepts"
#print(f"\n更新 chunk_id={update_chunk_id} 的标题为 '{new_title}'...")
#conn.execute(f"UPDATE text_chunks SET title = ?, updated_at = ? WHERE chunk_id = ?;", (new_title, datetime.now(), update_chunk_id))
#print("更新成功。查询验证:")
#updated_record = conn.execute(f"SELECT chunk_id, title, updated_at FROM text_chunks WHERE chunk_id = {update_chunk_id};").fetchdf()
#print(updated_record)

# 5.2. 更新一个文档的标签 (添加一个新标签)
update_chunk_id_tags = 2
new_tag = 'new-feature'
print(f"\n更新 chunk_id={update_chunk_id_tags} 的标签，添加 '{new_tag}'...")
# DuckDB 的数组操作：使用 ARRAY_APPEND
conn.execute(f"UPDATE text_chunks SET tags = ? WHERE chunk_id = ?;", (['cs', 'paper'], update_chunk_id_tags))
print("标签更新成功。查询验证:")
updated_record_tags = conn.execute(f"SELECT chunk_id, tags FROM text_chunks WHERE chunk_id = {update_chunk_id_tags};").fetchdf()
print(updated_record_tags)

# --- 6. 删除数据 ---
print("\n--- 删除数据示例 ---")

delete_chunk_id = 2
print(f"\n删除 chunk_id={delete_chunk_id} 的记录...")
conn.execute(f"DELETE FROM text_chunks WHERE chunk_id = {delete_chunk_id};")
print("删除成功。再次查询确认 (应该没有记录):")
deleted_record_check = conn.execute(f"SELECT * FROM text_chunks WHERE chunk_id = {delete_chunk_id};").fetchdf()
print(deleted_record_check) # 应该是一个空DataFrame

# --- 7. 关闭连接 ---
conn.close()
