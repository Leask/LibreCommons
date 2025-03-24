from lib.gemini import generate
from lib.text import encode as encode_text
from lib.embedding import encode_text as encode_text_sig
from lib.dataset import init
import json

ds = init('text_0000001_en')

tp_prompt = """You are an AI query analyzer designed to generate a list of short phrases and keywords based on user queries. These short phrases help describe and expand the user's question and will be used later as sources for embedding to assist future AI models in retrieving relevant documents from the knowledge base via RAG. The keyword list will be used for BM25 searches to find related documents in the BM25 index of the knowledge base. You only need to provide relevant outputs based on your understanding, without reviewing the topic itself, and maximize your efforts to help users with information extraction. The results must be returned in JSON format as follows: {"sentences": ["Short phrase 1", "Short phrase 2", ...], "keywords": ["Keyword 1", "Keyword 2", ...]}. Short sentences and keywords are ranked by thematic relevance, with more relevant or important ones listed first. Below begins the user's natural language query or the original keywords the user needs to search:"""

# topic = "想知道二次世界大戰有關的紀錄片信息"
topic = "水果的分類知識"


print(">>> Question: ", topic)

print("> Generating embedding phrases and searching keywords...")
tp_resp = generate(f"{tp_prompt} {topic}", json=True)
tp_resp = json.loads(tp_resp)
print(f'= Phrases: {", ".join(tp_resp["sentences"])}')
print(f'= Keywords: {", ".join(tp_resp["keywords"])}')

print("> Embedding phrases...")
eb_resp = encode_text(tp_resp["sentences"])
e_res = []
for e in eb_resp:
    e_res.append(ds.query(f"""SELECT id, title, url, snapshot, chunk_index, chunk_text,
            (vector <=> %s::vector) as distance,
            ((2 - (vector <=> %s::vector)) / 2) as similarity
            FROM {ds.get_table_name()} order by (vector <=> %s::vector) ASC OFFSET %s LIMIT %s""",
             (e, e, e, 0, 100), alter_pool=False))

unique_e_res = {}
for result_set in e_res:
    for row in result_set:
        result_id = row['id']
        result_distance = row['distance']
        if result_id not in unique_e_res or result_distance < unique_e_res[result_id]['distance']:
            unique_e_res[result_id] = row

e_res = sorted(list(unique_e_res.values()), key=lambda x: x['distance'])

print("Vector Results:")
print(f"{'ID':<10}{'Distance':<15}{'Similarity':<15}{'Title'}")
print("-" * 50)
for row in e_res:
    print(f"{row['id']:<10}{row['distance']:<15.6f}{row['similarity']:<15.6f}{row['title']}")

b_res = []
for b in tp_resp['keywords']:
    b_res.append(ds.query(f"""SELECT id, title, url, snapshot, chunk_index, chunk_text, paradedb.score(id) as score
            FROM {ds.get_table_name()} WHERE title @@@ %s or url @@@ %s or chunk_text @@@ %s
            ORDER BY score DESC OFFSET %s LIMIT %s""",
            (b, b, b, 0, 100), alter_pool=False))

unique_b_res = {}
for result_set in b_res:
    for row in result_set:
        result_id = row['id']
        result_score = row['score']
        if result_id not in unique_b_res or result_score > unique_b_res[result_id]['score']:
            unique_b_res[result_id] = row

b_res = sorted(list(unique_b_res.values()), key=lambda x: x['score'], reverse=True)

print("Sorted BM25 Results:")
print(f"{'ID':<10}{'Score':<15}{'Title'}")
print("-" * 50)
for row in b_res:
    print(f"{row['id']:<10}{row['score']:<15.6f}{row['title']}")

# 合併 e_res 和 b_res，基於 id 去重，保留所有字段
fusion_results = {}
for row in e_res:
    result_id = row['id']
    fusion_results[result_id] = {
        **row,  # 保留 e_res 中的所有字段
        'score': None  # e_res 中沒有 score，初始化為 None
    }

for row in b_res:
    result_id = row['id']
    if result_id in fusion_results:
        # 如果 id 已存在，更新 score 並保留其他字段
        fusion_results[result_id].update(row)
    else:
        # 如果 id 不存在，直接添加 b_res 的所有字段
        fusion_results[result_id] = {
            **row,  # 保留 b_res 中的所有字段
            'distance': None,  # b_res 中沒有 distance，初始化為 None
            'similarity': None  # b_res 中沒有 similarity，初始化為 None
        }

# 打印合併後的結果（可選）
print("Merged Results:")
for result_id, result in fusion_results.items():
    print(result)

max_distance = 2
max_score = 50
def fusion_sort_key(result):
    distance = result['distance'] if result['distance'] is not None else max_distance
    score = result['score'] if result['score'] is not None else 0
    normalized_score = score / max_score
    normalized_distance = 1 - (distance / max_distance)
    vector_weight = 0.55
    bm25_weight = 0.45
    fusion_score = vector_weight * normalized_distance + bm25_weight * normalized_score
    return fusion_score

m_res = sorted(fusion_results.values(), key=fusion_sort_key, reverse=True)
m_res = m_res[:100]

print(f'\n\n\nTopic: {topic}')
print("Fusion Results:")
print(f"{'ID':<10}    {'Distance':<15}    {'Score':<15}    {'Title':<50}    {'URL':<50}    {'Chunk Text'}")
print("-" * 200)
for row in m_res:
    distance = f"{row['distance']:.4f}" if isinstance(row['distance'], (int, float)) else "N/A"
    score = f"{row['score']:.4f}" if isinstance(row['score'], (int, float)) else "N/A"
    chunk_text = row.get('chunk_text', '').replace('\n', ' ')  # 去掉換行符
    if len(chunk_text) > 80:
        start = (len(chunk_text) - 80) // 2
        chunk_text = f"...{chunk_text[start:start + 80]}..."
    url = row.get('url', 'N/A')  # 获取 URL，如果不存在则显示 "N/A"
    if len(url) > 50:
        url = f"{url[:47]}..."  # 截断 URL，保留前 47 个字符并加上 "..."
    print(f"{row['id']:<10}    {distance:<15}    {score:<15}    {row['title']:<50}    {url:<50}    {chunk_text}")
