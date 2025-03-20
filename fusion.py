from lib.gemini import generate
from lib.text import encode as encode_text
from lib.embedding import encode_text as encode_text_sig
from lib.dataset import init
import json

ds = init('text_0000001_en')

tp_prompt = """You are an AI query analyzer designed to generate a list of short phrases and keywords based on user queries. These short phrases help describe and expand the user's question and will be used later as sources for embedding to assist future AI models in retrieving relevant documents from the knowledge base via RAG. The keyword list will be used for BM25 searches to find related documents in the BM25 index of the knowledge base. You only need to provide relevant outputs based on your understanding, without reviewing the topic itself, and maximize your efforts to help users with information extraction. The results must be returned in JSON format as follows: {"sentences": ["Short phrase 1", "Short phrase 2", ...], "keywords": ["Keyword 1", "Keyword 2", ...]}. Short sentences and keywords are ranked by thematic relevance, with more relevant or important ones listed first. Below begins the user's natural language query or the original keywords the user needs to search:"""

topic = "想知道二次世界大戰有關的紀錄片信息"

print(">>> Question: ", topic)

print("> Generating embedding phrases and searching keywords...")
tp_resp = generate(f"{tp_prompt} {topic}", json=True)
tp_resp = json.loads(tp_resp)
print(f'= Phrases: {", ".join(tp_resp["sentences"])}')
print(f'= Keywords: {", ".join(tp_resp["keywords"])}')

print("> Embedding phrases...")
eb_resp = encode_text(tp_resp["sentences"])
for e in eb_resp:
    print(e)
    e_res = ds.query(f"""SELECT id, title, url, snapshot, chunk_index, chunk_text,
            (vector <=> %s) as distance,
            ((2 - (vector <=> %s)) / 2) as similarity
             FROM {ds.get_table_name()} order by (vector <=> %s) ASC OFFSET %s LIMIT %s""",
             (e, e, e, 0, 100))
    print(e_res)
