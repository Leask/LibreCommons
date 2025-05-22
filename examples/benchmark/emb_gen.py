import os
import sys
import csv
from time import perf_counter
import aiohttp
import asyncio

# Add project root to Python path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, project_root)

from lib.text import encode as encode_text

TEI_URL_BASE = "http://127.0.0.1:3000"

async def text_encode_TEI(input: list) -> list:
    headers = {"Content-Type": "application/json"}
    query_prefix = 'query: '
    query_input = {"inputs": "{}{}".format(query_prefix, input[0])}

    async with aiohttp.ClientSession() as session:
        async with session.post(f"{TEI_URL_BASE}/embed", json=query_input, headers=headers) as response:
            if response.status == 200:
                return await response.json()
            else:
                print("Error:", response.status, await response.text())
                return []


def process_queries(input_file="queries.txt", output_file="vector.csv"):
    """
    Reads queries from input_file, encodes them, and saves them to output_file in CSV format.
    """
    with open(input_file, 'r', encoding='utf-8') as infile, \
         open(output_file, 'w', newline='', encoding='utf-8') as outfile:
        csv_writer = csv.writer(outfile)

        for line in infile:
            query_text = line.strip()
            if not query_text:  # Skip empty lines
                continue
            #embs = encode_text([query_text], query=True)
            embs = asyncio.run(text_encode_TEI([query_text]))
            embedding_str = str(embs[0]) 
            csv_writer.writerow([query_text, embedding_str])

if __name__ == "__main__":
    #_ = encode_text(["warm"], query=True)
    t1 = perf_counter()
    process_queries()
    t2 = perf_counter()
    print("Processing complete. Output saved to vector.csv. in seconds:", t2-t1)
