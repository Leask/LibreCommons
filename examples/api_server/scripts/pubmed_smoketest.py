import asyncio
import sys

try:
    from handler._pubmed import query_pubmed, QueryConfigurationPubMed
except ModuleNotFoundError:
    print("Could not import handler modules. Please run this script from the api_server root, e.g.\npython scripts/pubmed_smoketest.py")
    sys.exit(1)

async def main():
    cfg = QueryConfigurationPubMed(
        refine_query=False,          # avoid the local refine service
        abstract_vector_weight=0.0,  # skip vector searches if embeddings not available
        introduction_vector_weight=0.0,
    )
    results = await query_pubmed("type 2 diabetes", max_results=5, config=cfg, debug=True)
    for row in results:
        print(row["id"], row["title"][:80], row["url"])

asyncio.run(main())
