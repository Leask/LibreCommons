from dotenv import load_dotenv
load_dotenv()

import asyncio
import handler
from auth import setup_auth, AuthManager
import os
import signal
import uvicorn
import warnings
import traceback

from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentSkill
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile, Response
from fastapi.responses import PlainTextResponse, JSONResponse
from fastmcp import FastMCP
from handler import ArxivAgentExecutor # type: ignore[import-untyped]
from multiprocessing import Process
from pydantic import BaseModel
from pydantic import ConfigDict
from typing import List, Union, Dict

from handler import (
    # query_wikipedia as _query_wikipedia,
    # query_image as _query_image,
    query_arxiv as _query_arxiv,
    get_arxiv_meta_by_paper_id as _get_arxiv_meta_by_paper_id,
    get_arxiv_markdown_by_hash as _get_arxiv_markdown_by_hash,
    get_session as _get_session,
    get_chat_history as _get_chat_history,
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


class GetMarkdown(BaseModel):
    markdown: str


class ErrorResp(BaseModel):
    error: str
    message: str


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        handler.init()
    except Exception as e:
        print(f"Failed to initialize services: {str(e)}")
        raise e
    yield
    handler.clean()


app = FastAPI(
    lifespan=lifespan,
    title="arXiv query service",
    description="Restful, MCP, A2A multiple services for query arXiv papers, get arXiv paper metadata, get arXiv paper markdown and any other related questions about arXiv, papers, research, etc.",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    root_path="/api/v1"
)

auth_manager: AuthManager = setup_auth(app)
# A separate FastAPI app for MCP so we can control which endpoints
# are exposed as MCP tools (exclude markdown endpoints).
mcp_app = FastAPI(
    title="arXiv MCP tools",
    version="1.0.0",
)


# @app.post("/wikipedia/query", response_model=SearchResp, tags=["Search"], operation_id="search_wikipedia")
# async def query_wikipedia(request: TextRequestWiki):
#     """
#     Seek common ground knowledge using a text query from Wikipedia.

#     Args:
#         request (TextRequestWiki): The search request containing text query and pagination parameters

#     Returns:
#         dict: Search results containing articles from Wikipedia

#     Raises:
#         HTTPException: If services are not initialized or search fails
#     """
#     try:
#         # Generate embedding for the input text
#         results, images = await _query_wikipedia(request.query, request.max_results, request.options)
#         return {"results": results, "images": images}

#     except Exception as e:
#         print(f"Search failed: {str(e)}")
#         raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.post("/arxiv/query", response_model=SearchRespArxiv, tags=["query", "arxiv", "paper", "search", "topic"], operation_id="query_arxiv_papers")
async def query_arxiv(request: TextRequestArxiv, auth_user: dict = Depends(auth_manager.auth_dependency())):
    """
    Query arXiv papers by topic.

    Args:
        request (TextRequestArxiv): The search request containing topic, max_results and options

    Returns:
        dict: Query results containing papers from arXiv

    Raises:
        HTTPException: If services are not initialized or search fails
    """
    try:
        # Generate embedding for the input text
        papers = await _query_arxiv(request.query, request.max_results, request.options)
        return {"papers": papers}

    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Search failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.get("/arxiv/meta/{paper_id}", response_model=GetRespArxiv, tags=["get", "arxiv", "paper", "metadata", "meta", "id"], operation_id="get_arxiv_meta")
async def get_arxiv_meta(paper_id: str):
    """
    Get an arXiv paper metadata by its ID.
    """
    try:
        res = await _get_arxiv_meta_by_paper_id(paper_id)
        if res is None:
            raise HTTPException(status_code=404, detail=f"Paper {paper_id} not found")
        return {"paper": res}
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            raise e
        else:
            raise HTTPException(status_code=500, detail=f"Get failed: {str(e)}")


def render_markdown(content: str):
    return PlainTextResponse(content=content, media_type="text/markdown")


@app.get(
    "/arxiv/md/{hash}",
    tags=["get", "arxiv", "paper", "markdown", "md", "hash"],
    operation_id="get_arxiv_md",
    response_class=PlainTextResponse,
)
async def get_arxiv_md(hash: str):
    """
    Get an arXiv paper markdown by its hash.

    Returns:
        The markdown content of the paper as plain text with media type text/markdown
    """
    try:
        markdown = await _get_arxiv_markdown_by_hash(hash)
        if not markdown:
            return PlainTextResponse(content=f"Paper {hash} not found", status_code=404)
        return render_markdown(markdown)
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            return PlainTextResponse(content=str(e.detail) if hasattr(e, "detail") else "Error", status_code=e.status_code)
        else:
            return PlainTextResponse(content=f"Get failed: {str(e)}", status_code=500)


@app.get(
    "/arxiv/markdown/{hash}",
    tags=["get", "arxiv", "paper", "markdown", "md", "hash"],
    operation_id="get_arxiv_markdown",
    response_model=GetMarkdown,
)
async def get_arxiv_markdown(hash: str):
    """
    Get an arXiv paper markdown by its hash.

    Returns:
        JSON {"markdown": str}
    """
    try:
        markdown = await _get_arxiv_markdown_by_hash(hash)
        if not markdown:
            raise HTTPException(status_code=404, detail=f"Paper {hash} not found")
        return {"markdown": markdown}
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            return JSONResponse(
                status_code=e.status_code,
                content={
                    "error": "server_error",
                    "message": str(e.detail) if hasattr(e, "detail") else "Error"
                }
            )
        return JSONResponse(status_code=500, content={"error": "server_error", "message": str(e)})


# Disable image search for now
# @app.post("/image/query", response_model=SearchResp, tags=["Search"], operation_id="search_image")
# async def query_image(
#     image_file: UploadFile = File(...),
#     max_results: int = Form(20)
# ):
#     """
#     Seek common ground knowledge using an image query.

#     Args:
#         image_file (UploadFile): The image file to search with.
#         max_results (int): Maximum number of results to return.

#     Returns:
#         dict: Search results containing similar images

#     Raises:
#         HTTPException: If services are not initialized or search fails
#     """
#     try:
#         results, images = await _query_image(
#             image_file=image_file,
#             max_results=max_results
#         )
#         return {"results": results, "images": images}

#     except Exception as e:
#         print(f"Image search failed: {str(e)}")
#         raise HTTPException(status_code=500, detail=f"Image search failed: {str(e)}")

# Session read endpoints
@app.get("/session/{session_id}", tags=["session"], operation_id="get_session_with_history")
async def get_session_with_history(session_id: str, limit: int = 300):
    try:
        session = _get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        history = _get_chat_history(session_id, limit=min(limit, 300))
        return {
            "session": session.to_dict(),
            "history": [h.to_dict() for h in history],
        }
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e))


mcp_app.add_api_route(
    "/arxiv/query",
    query_arxiv,
    methods=["POST"],
    response_model=SearchRespArxiv,
    tags=["query", "arxiv", "paper", "search", "topic"],
    name="query_arxiv_papers",
)
mcp_app.add_api_route(
    "/arxiv/meta/{paper_id}",
    get_arxiv_meta,
    methods=["GET"],
    response_model=GetRespArxiv,
    tags=["get", "arxiv", "paper", "metadata", "meta", "id"],
    name="get_arxiv_meta",
)
mcp_app.add_api_route(
    "/arxiv/markdown/{hash}",
    get_arxiv_markdown,
    methods=["GET"],
    response_model=GetMarkdown,
    tags=["get", "arxiv", "paper", "markdown", "md", "hash"],
    name="get_arxiv_markdown",
)

# Generate an MCP server from the separate mcp_app (markdown endpoints hidden from MCP)
mcp_server = FastMCP.from_fastapi(mcp_app)


if __name__ == "__main__":
    # Suppress deprecation warnings
    warnings.filterwarnings("ignore", message=".*fork.*", category=DeprecationWarning)
    warnings.filterwarnings("ignore", message=".*websockets.legacy.*", category=DeprecationWarning)
    warnings.filterwarnings("ignore", message=".*WebSocketServerProtocol.*", category=DeprecationWarning)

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
        skill = AgentSkill(
            id='arxiv_query_skill',
            name='Arxiv query skill',
            description="""
This skill will help you to query arXiv papers, get arXiv paper metadata, get arXiv paper markdown and any other related questions about arXiv, papers, research, etc.

Any questions about arXiv, papers, research, etc. Please directly pass to this skill.
            """.strip(),
            tags=['arxiv', 'papers', 'chat'],
            examples=[
                "What is the latest paper on CUDA?"
            ],
            input_modes=['text/plain'],
        )
        # --8<-- [end:AgentSkill]
        # --8<-- [start:AgentCard]
        # This will be the public-facing agent card
        public_agent_card = AgentCard(
            name='Arxiv query agent',
            description="""
This agent will help you to query arXiv papers, get arXiv paper metadata, get arXiv paper markdown and any other related questions about arXiv, papers, research, etc.

Any questions about arXiv, papers, research, etc. Please directly pass to this agent.
            """.strip(),
            url=a2a_card_url,
            version='1.0.0',
            default_input_modes=['text/plain', 'application/json'],
            default_output_modes=['text/plain', 'application/json', 'text/markdown'],
            capabilities=AgentCapabilities(streaming=True),
            skills=[skill],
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
