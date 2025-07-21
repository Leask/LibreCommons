from lib.text import encode as encode_text
from lib.dataset import init

SUB_QUERY_COUNT = 10

ds = init('arxiv_embed_section_text')

def query_section(vector):

def query(topic):
    topic = 'omputer graphic'
    embed_topic = encode_text([topic], query=True)
    formatted_vector = '[' + ','.join(map(str, embed_topic[0])) + ']'
    res_vector = ds.query(
        f"""SELECT id,
        (introduction_vector <=> %s) as distance,
        ((2 - (introduction_vector <=> %s)) / 2) as similarity
        FROM {ds.get_table_name()} ORDER BY (introduction_vector <=> %s) ASC OFFSET %s LIMIT %s""",
        (formatted_vector, formatted_vector,
            formatted_vector, 0, SUB_QUERY_COUNT)
    )
    print(res_vector);

__all__ = [
    "query",
]
