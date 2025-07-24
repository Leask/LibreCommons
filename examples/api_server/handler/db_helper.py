SUB_QUERY_COUNT = 300


def escape_bm25_query_simple(q: str) -> str:
    if not isinstance(q, str):
        return q
    return q.replace("'", r"\'")


def tempalte_vector_search_ts_ms_marco(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id, item_id, answers, query, passage_text, is_selected, url, query_id, query_type, well_formed_answers, passage_id,
        (vector <=> %s::vector) as distance,
        ((2 - (vector <=> %s::vector)) / 2) as similarity
        FROM {table_name} order by (vector <=> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_ms_marco(table_name: str, b: any) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, item_id, answers, query, passage_text, is_selected, url, query_id, query_type, passage_id,
        well_formed_answers, paradedb.score(passage_text) as score
        FROM {table_name} WHERE passage_text @@@ %s
        ORDER BY score DESC OFFSET %s LIMIT %s"""
    values = (b, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_vector_search_ts_wikipedia_en_embed(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id, title, url, snapshot, source_id, chunk_index, chunk_text,
        (vector <=> %s::vector) as distance,
        ((2 - (vector <=> %s::vector)) / 2) as similarity
        FROM {table_name} ORDER BY (vector <=> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_wikipedia_en_embed(table_name: str, b: any) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, title, url, snapshot, source_id, chunk_index, chunk_text, paradedb.score(id) as score
        FROM {table_name} WHERE title @@@ %s or chunk_text @@@ %s
        ORDER BY score DESC OFFSET %s LIMIT %s"""
    values = (b, b, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_vector_search_is_pd12m(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id, url, caption, processed_storage_id, aspect_ratio, exif, source,
        (vector <-> %s::vector) as distance,
        (1 / (1 + (vector <-> %s::vector))) AS similarity
        FROM {table_name} ORDER BY (vector <-> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_vector_search_ts_arxiv_embed_abstract(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id,
        (vector <=> %s::vector) as vector_distance,
        ((2 - (vector <=> %s::vector)) / 2) as vector_similarity
        FROM {table_name} ORDER BY (vector <=> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_vector_search_ts_arxiv_embed_section_text(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id,
        (introduction_vector <=> %s::vector) as vector_distance,
        ((2 - (introduction_vector <=> %s::vector)) / 2) as vector_similarity
        FROM {table_name} ORDER BY (introduction_vector <=> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_arxiv(table_name: str, b: any) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, paradedb.score(id) as bm25_score
        FROM {table_name} WHERE title @@@ %s or abstract @@@ %s
        ORDER BY bm25_score DESC OFFSET %s LIMIT %s"""
    values = (b, b, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_arxiv_sections(table_name: str, b: any) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, paradedb.score(id) as bm25_score
        FROM {table_name} WHERE introduction_text @@@ %s
        ORDER BY bm25_score DESC OFFSET %s LIMIT %s"""
    values = (b, 0, SUB_QUERY_COUNT)
    return sql, values


def fetch_arxiv_paper_info(ids: list) -> tuple:
    sql = f"""SELECT ts_arxiv.id, ts_arxiv.paper_id, ts_arxiv.submitter,
        ts_arxiv.authors, ts_arxiv.title, ts_arxiv.comments,
        ts_arxiv.journal_ref, ts_arxiv.doi, ts_arxiv.report_no,
        ts_arxiv.versions, ts_arxiv.url, ts_arxiv.license,
        ts_arxiv.abstract, ts_arxiv.categories_flat as categories,
        ts_arxiv.citation_count, ts_arxiv.pub_date_year_month,
        ts_arxiv_sections.introduction_text
        FROM ts_arxiv
        LEFT JOIN ts_arxiv_sections ON ts_arxiv.id = ts_arxiv_sections.id
        WHERE ts_arxiv.id IN ({','.join([str(id) for id in ids])})"""
    return sql, ()
