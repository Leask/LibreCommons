from dotenv import load_dotenv
load_dotenv()

from contextlib import asynccontextmanager
from fastapi import FastAPI, File, Form, HTTPException, UploadFile, Response
from fastmcp import FastMCP
from pydantic import BaseModel
from typing import List, Union, Dict
import handler
import tarfile
import io
import aiohttp

class TextRequest(BaseModel):
    query: str
    max_results: int = 20
    options: handler.QueryConfiguration = handler.QueryConfiguration()

    class Config:
        json_schema_extra = {
            "example": {
                "query": "I want to know information about documentaries related to World War II.",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "vector_weight": 0.9,
                    "bm25_weight": 0.1,
                    "search_type": "all",
                    "refresh": False,
                },
            }
        }

class SearchResultTextItem(BaseModel):
    score: float
    url: str
    title: str
    text: str

class SearchArxivResultTextItem(BaseModel):
    paper_id: str
    submitter: List[str]
    authors: List[str]
    title: str
    comments: str
    journal_ref: str
    doi: str
    report_no: str
    versions: List[Union[str, Dict]]
    url: str
    license: str
    abstract: str
    categories: List[str]
    citation_count: Union[int, None]
    pub_date_year_month: int
    introduction: str
    hash: str
    vector_distance: float
    vector_similarity: float
    bm25_score: float
    fusion_score: float
    rank_score: float

class ArxivMetaItem(BaseModel):
    paper_id: str
    submitter: List[str]
    authors: List[str]
    title: str
    comments: str
    journal_ref: str
    doi: str
    report_no: str
    versions: List[Union[str, Dict]]
    url: str
    license: str
    abstract: str
    categories: List[str]
    citation_count: Union[int, None]
    pub_date_year_month: int
    introduction: str
    hash: str

class SearchResultImageItem(BaseModel):
    score: float
    url: str
    caption: str
    processed_storage_id: str
    aspect_ratio: float
    exif: dict
    source: List[str]
    distance: float

class SearchResp(BaseModel):
    results: List[SearchResultTextItem]
    images: List[SearchResultImageItem]

    class Config:
        json_schema_extra = {
            "example": {
                "results": [
                    {
                        "score": 0.5678,
                        "url": "http://example.com",
                        "title": "Example Title",
                        "text": "Example text content related to the query."
                    }
                ],
                "images": [
                    {
                        "score": 0.1234,
                        "url": "http://example.com/image.jpg",
                        "caption": "Example image caption."
                    }
                ]
            }
        }

class SearchRespArxiv(BaseModel):
    papers: List[SearchArxivResultTextItem]

    class Config:
        json_schema_extra = {
            "example": {
                "papers": [
                    {
                        "paper_id": "2209.XXXXX",
                        "submitter": ["Example Submitter"],
                        "authors": ["Example Author 1", "Example Author 2", "Example Author 3"],
                        "title": "Example Title",
                        "comments": "Example comments",
                        "journal_ref": "",
                        "doi": "",
                        "report_no": "",
                        "versions": ["v1", "v2"],
                        "url": "https://arxiv.org/pdf/2209.XXXXX",
                        "license": "http://creativecommons.org/licenses/by/4.0/",
                        "abstract": "Example abstract",
                        "categories": ["Example Category 1", "Example Category 2", "Example Category 3"],
                        "citation_count": None,
                        "introduction": "Example introduction",
                        "hash": "000002a9e37b68f1fd6ed23ddf6d3ad07bd0d60722c094a6391fb2ba8a6fcf03",
                        "vector_distance": 0.1234,
                        "vector_similarity": 0.5678,
                        "bm25_score": 0.9876,
                        "fusion_score": 0.9876,
                        "rank_score": 0.9876,
                    }
                ]
            }
        }

class GetRespArxiv(BaseModel):
    paper: ArxivMetaItem

    class Config:
        json_schema_extra = {
            "example": {
                "paper": {
                    "paper_id": "2209.XXXXX",
                    "submitter": ["Example Submitter"],
                    "authors": ["Example Author 1", "Example Author 2", "Example Author 3"],
                    "title": "Example Title",
                    "comments": "Example comments",
                    "journal_ref": "",
                    "doi": "",
                    "report_no": "",
                    "versions": ["v1", "v2"],
                    "url": "https://arxiv.org/pdf/2209.XXXXX",
                    "license": "http://creativecommons.org/licenses/by/4.0/",
                    "abstract": "Example abstract",
                    "categories": ["Example Category 1", "Example Category 2", "Example Category 3"],
                    "citation_count": None,
                    "introduction": "Example introduction",
                    "hash": "000002a9e37b68f1fd6ed23ddf6d3ad07bd0d60722c094a6391fb2ba8a6fcf03",
                }
            }
        }

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await handler.init()
    except Exception as e:
        print(f"Failed to initialize services: {str(e)}")
        raise e

    yield

    await handler.clean()

app = FastAPI(
    lifespan=lifespan,
    title="Retrieval API",
    description="API for retrieval of documents from the knowledge base",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    root_path="/api/v1"
)

@app.post("/wikipedia/query", response_model=SearchResp, tags=["Search"], operation_id="cg_search_wikipedia")
async def query_wikipedia(request: TextRequest):
    """
    Seek common ground knowledge using a text query from Wikipedia.

    Args:
        request (TextRequest): The search request containing text query and pagination parameters

    Returns:
        dict: Search results containing articles from Wikipedia

    Raises:
        HTTPException: If services are not initialized or search fails
    """
    try:
        # Generate embedding for the input text
        results, images = await handler.query_wikipedia(request.query, request.max_results, request.options)
        return {"results": results, "images": images}

    except Exception as e:
        print(f"Search failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")

@app.post("/arxiv/query", response_model=SearchRespArxiv, tags=["Search"], operation_id="cg_search_arxiv")
async def query_arxiv(request: TextRequest):
    """
    Seek common ground knowledge using a text query from arXiv.

    Args:
        request (TextRequest): The search request containing text query and pagination parameters

    Returns:
        dict: Search results containing papers from arXiv

    Raises:
        HTTPException: If services are not initialized or search fails
    """
    try:
        # Generate embedding for the input text
        papers = await handler.query_arxiv(request.query, request.max_results, request.options)
        return {"papers": papers}

    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            import traceback
            print(traceback.format_exc())
        else:
            print(f"Search failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.get("/arxiv/meta/{paper_id}", response_model=GetRespArxiv, tags=["Get"], operation_id="cg_get_arxiv_meta")
async def get_arxiv_meta(paper_id: str):
    """
    Get an arxiv paper metadata by its ID.
    """
    try:
        res = await handler.get_arxiv_meta_by_paper_id(paper_id)
        if res is None:
            raise HTTPException(status_code=404, detail=f"Paper {paper_id} not found")
        return {"paper": res}
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            import traceback
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            raise e
        else:
            raise HTTPException(status_code=500, detail=f"Get failed: {str(e)}")


async def download_paper_tar(hash: str) -> str:
    paper_tar_url = f"{os.getenv('S3_ROOT')}/artifacts_{hash}.tar"
    print(f"⏬ Downloading: {paper_tar_url}")
    async with aiohttp.ClientSession() as session:
        async with session.get(paper_tar_url) as response:
            tar_data = await response.read()
            with tarfile.open(fileobj=io.BytesIO(tar_data), mode='r:*') as tar:
                for member in tar.getmembers():
                    if member.name.endswith('.md'):
                        f = tar.extractfile(member)
                        if f:
                            content = f.read().decode('utf-8')
                            return content
    raise HTTPException(status_code=404, detail="Markdown file not found")

def render_markdown(content: str):
    return Response(content=content, media_type="text/markdown")

@app.get(
    "/arxiv/md/{hash}",
    tags=["Get"],
    operation_id="cg_get_arxiv_markdown",
    response_class=Response,
    responses={
        200: {
            "description": "Markdown content of the paper",
            "content": {
                "text/markdown": {
                    "schema": {"type": "string"}
                }
            }
        },
        404: {
            "description": "Paper not found",
            "content": {
                "application/json": {
                    "schema": {"type": "object", "properties": {"detail": {"type": "string"}}}
                }
            }
        },
        500: {
            "description": "Internal server error",
            "content": {
                "application/json": {
                    "schema": {"type": "object", "properties": {"detail": {"type": "string"}}}
                }
            }
        }
    }
)

async def get_arxiv_markdown(hash: str):
    """
    Get an arxiv paper markdown by its ID.

    Returns:
        The markdown content of the paper as plain text with media type text/markdown
    """
    try:
        res = await handler.get_arxiv_meta_by_hash(hash)
        if res is None:
            raise HTTPException(status_code=404, detail=f"Paper {hash} not found")
        try:
            markdown = await download_paper_tar(res['hash'])
            return render_markdown(markdown)
        except Exception as e:
            print('⚠️', e)
            fallback_content = '\n\n'.join([
                f"# {res['title']}",
                f"## Abstract\n{res['abstract']}",
                f"## Introduction\n{res['introduction']}",
            ])
            return render_markdown(fallback_content)
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            import traceback
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            raise e
        else:
            raise HTTPException(status_code=500, detail=f"Get failed: {str(e)}")


@app.post("/image/query", response_model=SearchResp, tags=["Search"], operation_id="cg_search_image")
async def query_image(
    image_file: UploadFile = File(...),
    max_results: int = Form(20)
):
    """
    Seek common ground knowledge using an image query.

    Args:
        image_file (UploadFile): The image file to search with.
        max_results (int): Maximum number of results to return.

    Returns:
        dict: Search results containing similar images

    Raises:
        HTTPException: If services are not initialized or search fails
    """
    try:
        results, images = await handler.query_image(
            image_file=image_file,
            max_results=max_results
        )
        return {"results": results, "images": images}

    except Exception as e:
        print(f"Image search failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Image search failed: {str(e)}")

# Generate an MCP server directly from the FastAPI app
mcp_server = FastMCP.from_fastapi(app)

if __name__ == "__main__":
    import os
    import signal
    from multiprocessing import Process
    import uvicorn
    import asyncio

    # A2A server {
    from a2a.server.apps import A2AStarletteApplication
    from a2a.server.request_handlers import DefaultRequestHandler
    from a2a.server.tasks import InMemoryTaskStore
    from a2a.types import (
        AgentCapabilities,
        AgentCard,
        AgentSkill,
    )
    from handler import (
        ArxivAgentExecutor,  # type: ignore[import-untyped]
    )
    # }

    port = os.getenv("API_SERVER_PORT", 8080)
    port = int(port)
    mcp_port = os.getenv("API_MCP_SERVER_PORT", port + 1)
    mcp_port = int(mcp_port)
    a2a_port = os.getenv("API_A2A_SERVER_PORT", port + 2)
    a2a_port = int(a2a_port)
    a2a_card_url = os.getenv("API_A2A_CARD_URL") or f'http://localhost:{a2a_port}/'
    def run_mcp_server():
        print(f"Starting MCP server on port {mcp_port}...")
        asyncio.run(mcp_server.run_sse_async(host="0.0.0.0", port=mcp_port))

    def run_a2a_server():
        print(f"Starting A2A server on port {a2a_port}...")
        # --8<-- [start:AgentSkill]
        skill = AgentSkill(
            id='query_arxiv',
            name='Query arxiv',
            description='Query arxiv papers',
            tags=['arxiv', 'papers'],
            examples=['CUDA', 'AI', 'LLM'],
        )
        # --8<-- [end:AgentSkill]
        # --8<-- [start:AgentCard]
        # This will be the public-facing agent card
        public_agent_card = AgentCard(
            name='Arxiv Agent',
            description='Query arxiv papers',
            url=a2a_card_url,
            version='1.0.0',
            default_input_modes=['text'],
            default_output_modes=['json'],
            capabilities=AgentCapabilities(streaming=True),
            skills=[skill],  # Only the basic skill for the public card
            supports_authenticated_extended_card=False,
        )
        # --8<-- [end:AgentCard]
        request_handler = DefaultRequestHandler(
            agent_executor=ArxivAgentExecutor(),
            task_store=InMemoryTaskStore(),
        )
        server = A2AStarletteApplication(
            agent_card=public_agent_card,
            http_handler=request_handler,
        )
        # 增加超时配置以支持长时间操作
        uvicorn.run(
            server.build(),
            host='0.0.0.0',
            port=a2a_port,
            timeout_keep_alive=300,  # 保持连接超时5分钟
            timeout_graceful_shutdown=300,  # 优雅关闭超时5分钟
        )

    def run_uvicorn_server():
        print(f"Starting Uvicorn server on port {port}...")
        uvicorn.run(app, host="0.0.0.0", port=port)

# Create separate processes for MCP server and Uvicorn server
    mcp_process = Process(target=run_mcp_server)
    uvicorn_process = Process(target=run_uvicorn_server)
    a2a_process = Process(target=run_a2a_server)

    # Function to handle SIGINT (Ctrl+C)
    def handle_sigint(signal_number, frame):
        print("\nShutting down gracefully...")
        mcp_process.terminate()
        a2a_process.terminate()
        uvicorn_process.terminate()
        mcp_process.join()
        a2a_process.join()
        uvicorn_process.join()
        print("All processes terminated.")
        exit(0)

    # Register the signal handler
    signal.signal(signal.SIGINT, handle_sigint)

    # Start both processes
    mcp_process.start()
    a2a_process.start()
    uvicorn_process.start()

    # Wait for both processes to complete
    mcp_process.join()
    a2a_process.join()
    uvicorn_process.join()
