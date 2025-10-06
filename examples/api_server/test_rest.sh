echo '{
  "max_results": 20,
  "options": {
    "title_bm25_share": 0.2,
    "abstract_bm25_share": 0.1,
    "introduction_bm25_share": 0.1,
    "abstract_vector_share": 0.3,
    "introduction_vector_share": 0.3,
    "title_bm25_weight": 0.2,
    "abstract_bm25_weight": 0.1,
    "introduction_bm25_weight": 0.1,
    "abstract_vector_weight": 0.2,
    "introduction_vector_weight": 0.2,
    "reference_weight": 0.1,
    "date_weight": 0.1,
    "refine_query": true,
    "rerank": true,
    "search_type": "all",
    "categories": ["cs.LG"],
    "date_range_start": 202405,
    "date_range_end": 202505
  },
  "query": "cuda"
}' | http POST http://127.0.0.1:8080/api/v1/arxiv/query

echo '{
  "max_results": 10,
  "options": {
    "refine_query": true,
    "rerank": true,
    "title_bm25_weight": 0.2,
    "abstract_bm25_weight": 0.1,
    "introduction_bm25_weight": 0.1,
    "abstract_vector_weight": 0.2,
    "introduction_vector_weight": 0.2,
    "reference_weight": 0.1,
    "date_weight": 0.1,
    "categories": ["Diabetes"],
    "date_range_start": 201901,
    "date_range_end": 202412
  },
  "query": "latest GLP-1 receptor agonist studies"
}' | http POST http://127.0.0.1:8080/api/v1/pubmed/query

# Example: query against remote deployment
# echo '{
#   "max_results": 20,
#   "options": {
#     "bm25_weight": 0.1,
#     "refine_query": true,
#     "rerank": true,
#     "search_type": "all",
#     "vector_weight": 0.9,
#     "categories": ["cs.LG"],
#     "date_range_start": 202405,
#     "date_range_end": 202505
#   },
#   "query": "cuda"
# }' | http POST https://search-api.kalos.art/api/v1/arxiv/query
