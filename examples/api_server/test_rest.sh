echo '{
  "max_results": 20,
  "options": {
    "bm25_weight": 0.1,
    "refine_query": true,
    "rerank": true,
    "search_type": "all",
    "vector_weight": 0.9,
    "categories": ["cs.LG"],
    "date_range_start": 202405,
    "date_range_end": 202505
  },
  "query": "cuda"
}' | http POST http://0.0.0.0:8080/api/v1/arxiv/query


echo '{
  "max_results": 20,
  "options": {
    "bm25_weight": 0.1,
    "refine_query": true,
    "rerank": true,
    "search_type": "all",
    "vector_weight": 0.9,
    "categories": [
      "cs.LG"
    ],
    "date_range_start": 202405,
    "date_range_end": 202505
  },
  "query": "cuda"
}' | http POST https://search-api.kalos.art/api/v1/arxiv/query
