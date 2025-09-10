from dotenv import load_dotenv
load_dotenv()

import handler
import json
import os

from contextlib import asynccontextmanager
from fastapi import FastAPI, File, Form, HTTPException, UploadFile, Response
from fastmcp import FastMCP
from pydantic import BaseModel
from pydantic import ConfigDict
from typing import List, Union, Dict

from handler import (
    query_wikipedia as _query_wikipedia,
    query_arxiv as _query_arxiv,
    get_arxiv_meta_by_paper_id as _get_arxiv_meta_by_paper_id,
    get_arxiv_markdown_by_hash as _get_arxiv_markdown_by_hash,
    query_image as _query_image,
)


class TextRequestWiki(BaseModel):
    query: str
    max_results: int = 20
    options: handler.QueryConfigurationWiki = handler.QueryConfigurationWiki()
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "query": "I want to know information about documentaries related to World War II.",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "vector_weight": 0.9,
                    "bm25_weight": 0.1,
                    "search_type": "all",
                },
            }
        }
    )


class TextRequestArxiv(BaseModel):
    query: str
    max_results: int = 20
    options: handler.QueryConfigurationArxiv = handler.QueryConfigurationArxiv()
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "query": "I want to know information about CUDA.",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "refresh": False,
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
                    "categories": ["cs.AI", "cs.LG"],
                    "date_range_start": 198905,
                    "date_range_end": 198907,
                    "refresh": False
                },
            }
        }
    )

class SearchWikiResultTextItem(BaseModel):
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
    title_bm25_score: float
    abstract_bm25_score: float
    introduction_bm25_score: float
    abstract_vector_distance: float
    abstract_vector_similarity: float
    introduction_vector_distance: float
    introduction_vector_similarity: float
    citation_score: float
    date_score: float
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

class SearchWikiResultImageItem(BaseModel):
    score: float
    url: str
    caption: str
    processed_storage_id: str
    aspect_ratio: float
    exif: dict
    source: List[str]
    distance: float

class SearchResp(BaseModel):
    results: List[SearchWikiResultTextItem]
    images: List[SearchWikiResultImageItem]

    model_config = ConfigDict(
        json_schema_extra={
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
    )

class SearchRespArxiv(BaseModel):
    papers: List[SearchArxivResultTextItem]

    model_config = ConfigDict(
        json_schema_extra={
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
                        "title_bm25_score": 0.1234,
                        "abstract_bm25_score": 0.5678,
                        "introduction_bm25_score": 0.9876,
                        "abstract_vector_distance": 0.1234,
                        "abstract_vector_similarity": 0.5678,
                        "introduction_vector_distance": 0.9876,
                        "introduction_vector_similarity": 0.9876,
                        "citation_score": 0.9876,
                        "date_score": 0.9876,
                        "fusion_score": 0.9876,
                        "rank_score": 0.9876,
                    }
                ]
            }
        }
    )

class GetRespArxiv(BaseModel):
    paper: ArxivMetaItem

    model_config = ConfigDict(
        json_schema_extra={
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
    )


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
async def query_wikipedia(request: TextRequestWiki):
    """
    Seek common ground knowledge using a text query from Wikipedia.

    Args:
        request (TextRequestWiki): The search request containing text query and pagination parameters

    Returns:
        dict: Search results containing articles from Wikipedia

    Raises:
        HTTPException: If services are not initialized or search fails
    """
    try:
        # Generate embedding for the input text
        results, images = await _query_wikipedia(request.query, request.max_results, request.options)
        return {"results": results, "images": images}

    except Exception as e:
        print(f"Search failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")

@app.post("/arxiv/query", response_model=SearchRespArxiv, tags=["Search"], operation_id="cg_search_arxiv")
async def query_arxiv(request: TextRequestArxiv):
    """
    Seek common ground knowledge using a text query from arXiv.

    Args:
        request (TextRequestArxiv): The search request containing text query and pagination parameters

    Returns:
        dict: Search results containing papers from arXiv

    Raises:
        HTTPException: If services are not initialized or search fails
    """
    try:
        # Generate embedding for the input text
        papers = await _query_arxiv(request.query, request.max_results, request.options)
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
        res = await _get_arxiv_meta_by_paper_id(paper_id)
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
        markdown = await _get_arxiv_markdown_by_hash(hash)
        if not markdown:
            raise HTTPException(status_code=404, detail=f"Paper {hash} not found")
        return render_markdown(markdown)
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
        results, images = await _query_image(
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
    import signal
    from multiprocessing import Process
    import uvicorn
    import asyncio
    import warnings

    # Suppress deprecation warnings
    warnings.filterwarnings("ignore", message=".*fork.*", category=DeprecationWarning)
    warnings.filterwarnings("ignore", message=".*websockets.legacy.*", category=DeprecationWarning)
    warnings.filterwarnings("ignore", message=".*WebSocketServerProtocol.*", category=DeprecationWarning)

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
    # for local testing
    # a2a_card_url = f'http://localhost:{a2a_port}/'
    def run_mcp_server():
        print(f"Starting MCP server on port {mcp_port}...")
        asyncio.run(mcp_server.run_http_async(host="0.0.0.0", port=mcp_port))

    def run_a2a_server():
        print(f"Starting A2A server on port {a2a_port}...")
        # --8<-- [start:AgentSkill]
        skill_0 = AgentSkill(
            id='chat_with_arxiv_agent',
            name='Chat with arxiv agent',
            description="""
                Chat with arxiv agent. Use this skill when you want to chat with arxiv agent.\n\n
            """,
            tags=['arxiv', 'papers', 'chat'],
            examples=[
                "What is the latest paper on CUDA?"
            ],
            input_modes=['text/plain'],
        )
        skill_1 = AgentSkill(
            id='query_arxiv_papers',
            name='Query arxiv papers',
            description="""
                Query arxiv papers by topic. Use this skill when you want to search for papers on a specific subject.\n\n
                **Parameters:**\n
                * `topic` (string, required): The search topic or keywords.\n
                * `max_results` (integer, optional, default: 20, maximum: 20): The maximum number of results to return.
            """,
            tags=['arxiv', 'papers', 'query'],
            examples=[json.dumps({
                "method": "query_arxiv_papers",
                "params": {"topic": "CUDA", "max_results": 10}
            })],
            # metadata={
            #     "input_schema": {
            #         "type": "object",
            #         "properties": {
            #             "skill_id": {
            #                 "type": "string",
            #                 "description": "The skill identifier",
            #                 "enum": ["query_arxiv_papers"]
            #             },
            #             "topic": {
            #                 "type": "string",
            #                 "description": "The research topic or keywords to search for papers"
            #             },
            #             "max_results": {
            #                 "type": "integer",
            #                 "description": "The maximum number of results to return"
            #             }
            #         },
            #         "required": ["skill_id", "topic"]
            #     },
            # },
        )
        skill_2 = AgentSkill(
            id='get_arxiv_paper_meta',
            name='Get arxiv paper metadata',
            description="""
                Get arxiv paper metadata by paper ID. Use this skill when you have a specific paper ID and want to get its metadata.\n\n
                **Parameters:**\n
                * `paper_id` (string, required): The paper ID.
            """,
            tags=['arxiv', 'papers', 'get', 'metadata'],
            examples=[json.dumps({
                "method": "get_arxiv_paper_meta",
                "params": {
                    "paper_id": "2506.08330"
                }
            })],
            # metadata={
            #     "input_schema": {
            #         "type": "object",
            #         "properties": {
            #             "skill_id": {
            #                 "type": "string",
            #                 "description": "The skill identifier",
            #                 "enum": ["get_arxiv_paper_meta"]
            #             },
            #             "paper_id": {
            #                 "type": "string",
            #                 "description": "The ArXiv paper ID (e.g., 2506.08330)"
            #             }
            #         },
            #         "required": ["skill_id", "paper_id"]
            #     },
            # },
        )
        skill_3 = AgentSkill(
            id='get_arxiv_paper_markdown',
            name='Get arxiv paper markdown',
            description="""
                Get arxiv paper markdown content by paper hash. Use this skill when you have a paper hash and want to get the full markdown content.\n\n
                **Parameters:**\n
                * `paper_hash` (string, required): The paper hash.
            """,
            tags=['arxiv', 'papers', 'get', 'markdown'],
            examples=[json.dumps({
                "method": "get_arxiv_paper_markdown",
                "params": {
                    "paper_hash": "185f022944fc25ab17d540493da2fb9c1105592a35eb5503e79959a5fa80a09d"
                }
            })],
            # metadata={
            #     "input_schema": {
            #         "type": "object",
            #         "properties": {
            #             "skill_id": {
            #                 "type": "string",
            #                 "description": "The skill identifier",
            #                 "enum": ["get_arxiv_paper_markdown"]
            #             },
            #             "paper_hash": {
            #                 "type": "string",
            #                 "description": "The hash value of the paper (64 character hex string)"
            #             }
            #         },
            #         "required": ["skill_id", "paper_hash"]
            #     },
            # },
        )
        # --8<-- [end:AgentSkill]
        # --8<-- [start:AgentCard]
        # This will be the public-facing agent card
        public_agent_card = AgentCard(
            name='II Arxiv Agent',
            description='Query arxiv papers, get arxiv paper metadata, and get arxiv paper markdown',
            url=a2a_card_url,
            version='1.0.0',
            default_input_modes=['text/plain', 'application/json'],
            default_output_modes=['text/plain', 'application/json', 'text/markdown'],
            capabilities=AgentCapabilities(streaming=True),
            skills=[skill_0, skill_1, skill_2, skill_3],
            # Only the basic skill for the public card:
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
            timeout_keep_alive=180,  # 保持连接超时3分钟
            timeout_graceful_shutdown=180,  # 优雅关闭超时3分钟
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

        # Terminate processes if they exist and are alive
        if mcp_process and mcp_process.is_alive():
            mcp_process.terminate()
        if a2a_process and a2a_process.is_alive():
            a2a_process.terminate()
        if uvicorn_process and uvicorn_process.is_alive():
            uvicorn_process.terminate()

        # Join processes if they exist
        if mcp_process:
            mcp_process.join()
        if a2a_process:
            a2a_process.join()
        if uvicorn_process:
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
