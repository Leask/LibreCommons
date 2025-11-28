import os
import sys
from unittest.mock import patch, MagicMock, AsyncMock
import pytest
from lib.iic_agent import get_chunks_ready, query_chunks_in_document

# ... existing imports ...


@pytest.mark.asyncio
async def test_query_chunks_in_documents_integration():
    """
    Integration test for querying chunks.
    Uses the same document ID as the insertion test.
    """
    document_id = "arxiv:hash:f2595d84a7e7fc01759fa03eea37facb"

    # Ensure data exists (re-run get_chunks_ready just in case)
    await get_chunks_ready(document_id)

    # Query
    keyword = "the"  # Common word
    results = await query_chunks_in_document(document_id, keyword, limit=3)

    print(f"\n[TEST] Query '{keyword}' returned {len(results)} chunks")
    for content in results:
        print(f" - Content: {content[:50]}...")

    assert len(results) <= 3
    if len(results) > 0:
        assert isinstance(results[0], str)

# ... existing imports ...


# Ensure we can import from lib
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))


@pytest.mark.asyncio
@patch('lib.iic_agent.execute_query')
@patch('lib.iic_agent.fetch_markdown_by_id_for_analysis', new_callable=AsyncMock)
@patch('lib.iic_agent.chunk')
async def test_get_chunks_ready_exists(mock_chunk, mock_fetch, mock_execute):
    # Setup: DB returns a row, indicating chunks exist
    mock_execute.return_value = [{"1": 1}]

    document_id = "pubmed:hash:b065c03f-9440-4f23-a9d3-d3a3a6e1226c"
    result = await get_chunks_ready(document_id)

    assert result is True
    # Verify: Only checked DB, didn't fetch or chunk
    mock_execute.assert_called_once()
    assert "SELECT 1 FROM ts_document_chunks" in mock_execute.call_args[0][0]
    mock_fetch.assert_not_called()
    mock_chunk.assert_not_called()


@pytest.mark.asyncio
@patch('lib.iic_agent.execute_query')
@patch('lib.iic_agent.fetch_markdown_by_id_for_analysis', new_callable=AsyncMock)
@patch('lib.iic_agent.chunk')
async def test_get_chunks_ready_new_success(mock_chunk, mock_fetch, mock_execute):
    # Setup:
    # 1. DB check returns empty (not exists)
    # 2. Fetch returns markdown
    # 3. Chunk returns list of chunks
    # 4. Insert should happen

    mock_execute.side_effect = [
        [],  # First call: Check exists -> Empty
        None  # Second call: Insert -> None
    ]
    mock_fetch.return_value = "Markdown content"
    mock_chunk.return_value = ["Chunk 1", "Chunk 2"]

    # Mock text_encode to return dummy embeddings
    with patch('lib.iic_agent.text_encode', new_callable=AsyncMock) as mock_encode:
        mock_encode.return_value = [[0.1]*768,
                                    [0.2]*768]  # Return list of vectors

        document_id = "pubmed:hash:b065c03f-9440-4f23-a9d3-d3a3a6e1226c"
        result = await get_chunks_ready(document_id)

        assert result is True

        # Verify calls
        assert mock_execute.call_count == 2

        # Verify encode called
        mock_encode.assert_called()

        # Check 1: Select
        assert "SELECT 1 FROM ts_document_chunks" in mock_execute.call_args_list[0][0][0]

        # Check 2: Insert
        insert_sql = mock_execute.call_args_list[1][0][0]
        insert_params = mock_execute.call_args_list[1][0][1]

        assert "INSERT INTO ts_document_chunks" in insert_sql
        assert "ON CONFLICT" in insert_sql
        # 2 chunks * 4 fields (doc_id, chunk_id, content, vector)
        assert len(insert_params) == 8


@pytest.mark.asyncio
@patch('lib.iic_agent.execute_query')
@patch('lib.iic_agent.fetch_markdown_by_id_for_analysis', new_callable=AsyncMock)
async def test_get_chunks_ready_fetch_fail(mock_fetch, mock_execute):
    # Setup: DB check empty, Fetch returns None
    mock_execute.return_value = []
    mock_fetch.return_value = None

    document_id = "pubmed:hash:b065c03f-9440-4f23-a9d3-d3a3a6e1226c"

    with pytest.raises(Exception) as excinfo:
        await get_chunks_ready(document_id)

    assert "Document analysis failed" in str(excinfo.value)
    mock_execute.assert_called_once()  # Only check called


@pytest.mark.asyncio
@patch('lib.iic_agent.execute_query')
@patch('lib.iic_agent.fetch_markdown_by_id_for_analysis', new_callable=AsyncMock)
@patch('lib.iic_agent.chunk')
async def test_get_chunks_ready_empty_chunks(mock_chunk, mock_fetch, mock_execute):
    # Setup: DB check empty, Fetch returns content, Chunk returns empty list
    mock_execute.return_value = []
    mock_fetch.return_value = "Some content"
    mock_chunk.return_value = []

    document_id = "pubmed:hash:b065c03f-9440-4f23-a9d3-d3a3a6e1226c"

    with pytest.raises(Exception) as excinfo:
        await get_chunks_ready(document_id)

    assert "Document chunking failed: No chunks produced" in str(excinfo.value)
    mock_execute.assert_called_once()  # Only check called, insert not called


@pytest.mark.asyncio
async def test_get_chunks_ready_integration_real_db():
    """
    Integration test using a real DB connection and real fetch.
    User requested: arxiv:hash:f2595d84a7e7fc01759fa03eea37facb
    """
    document_id = "arxiv:hash:f2595d84a7e7fc01759fa03eea37facb"

    # We DO NOT mock fetch_markdown_by_id_for_analysis.
    # We use the real function to ensure full pipeline correctness.

    from lib.db import execute_query
    try:
        # Clean up first
        execute_query(
            "DELETE FROM ts_document_chunks WHERE document_id = %s", (document_id,))
    except Exception as e:
        pytest.skip(f"DB connection failed or not configured: {e}")

    # Run function
    result = await get_chunks_ready(document_id)
    assert result is True

    # Verify data in DB
    rows = execute_query(
        "SELECT chunk_id, content FROM ts_document_chunks WHERE document_id = %s ORDER BY chunk_id", (document_id,))
    assert len(rows) > 0
    assert rows[0]['content']
    print(
        f"\n[TEST] Successfully inserted {len(rows)} chunks for {document_id}")


@pytest.mark.asyncio
async def test_get_chunks_ready_integration_real_db_pubmed():
    """
    Integration test using a real DB connection and real fetch for PubMed.
    User requested: pubmed:hash:b065c03f-9440-4f23-a9d3-d3a3a6e1226c
    """
    document_id = "pubmed:hash:b065c03f-9440-4f23-a9d3-d3a3a6e1226c"

    # We DO NOT mock fetch_markdown_by_id_for_analysis.
    # We use the real function to ensure full pipeline correctness.

    from lib.db import execute_query
    try:
        # Clean up first
        execute_query(
            "DELETE FROM ts_document_chunks WHERE document_id = %s", (document_id,))
    except Exception as e:
        pytest.skip(f"DB connection failed or not configured: {e}")

    # Run function
    result = await get_chunks_ready(document_id)
    assert result is True

    # Verify data in DB
    rows = execute_query(
        "SELECT chunk_id, content FROM ts_document_chunks WHERE document_id = %s ORDER BY chunk_id", (document_id,))
    assert len(rows) > 0
    assert rows[0]['content']
    print(
        f"\n[TEST] Successfully inserted {len(rows)} chunks for {document_id}")
