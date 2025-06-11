import json
import aiohttp
import asyncio
#127.0.0.1:3000/embed 

TEI_URL_BASE = "http://127.0.0.1:3000"

async def text_encode_TEI(chunk: str, query=False) -> list:

    if query is True:
        input = {'inputs': f"query: {chunk}"}
    else:
        input = {'inputs': chunk}
    headers = {"Content-Type": "application/json"}
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{TEI_URL_BASE}/embed", json=input, headers=headers) as response:
            if response.status == 200:
                return await response.json()
            else:
                print("Error:", response.status, await response.text())
                return []

##
#result = asyncio.run(text_encode_TEI("a movie of cat"))
#import pdb;pdb.set_trace()
#print(result)

