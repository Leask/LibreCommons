from lib.iic_agent import get_chunks_ready
import pytest
from unittest.mock import patch, MagicMock, AsyncMock
import sys
import os

# Ensure we can import from lib
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))


@pytest.mark.asyncio
@patch('lib.iic_agent.execute_query')
@patch('lib.iic_agent.fetch_markdown_by_id_for_analysis', new_callable=AsyncMock)
@patch('lib.iic_agent.chunk')
async def test_get_chunks_ready_exists(mock_chunk, mock_fetch, mock_execute):
    # Setup: DB returns a row, indicating chunks exist
    mock_execute.return_value = [{"1": 1}]

    document_id = "test_doc_id"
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

    document_id = "test_doc_id"
    result = await get_chunks_ready(document_id)

    assert result is True

    # Verify calls
    assert mock_execute.call_count == 2

    # Check 1: Select
    assert "SELECT 1 FROM ts_document_chunks" in mock_execute.call_args_list[0][0][0]

    # Check 2: Insert
    insert_sql = mock_execute.call_args_list[1][0][0]
    insert_params = mock_execute.call_args_list[1][0][1]

    assert "INSERT INTO ts_document_chunks" in insert_sql
    # 2 chunks * 3 fields (doc_id, chunk_id, content)
    assert len(insert_params) == 6
    assert insert_params[0] == document_id
    assert insert_params[1] == 0
    assert insert_params[2] == "Chunk 1"
    assert insert_params[3] == document_id
    assert insert_params[4] == 1
    assert insert_params[5] == "Chunk 2"


@pytest.mark.asyncio
@patch('lib.iic_agent.execute_query')
@patch('lib.iic_agent.fetch_markdown_by_id_for_analysis', new_callable=AsyncMock)
async def test_get_chunks_ready_fetch_fail(mock_fetch, mock_execute):
    # Setup: DB check empty, Fetch returns None
    mock_execute.return_value = []
    mock_fetch.return_value = None

    document_id = "test_doc_id"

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

    document_id = "test_doc_id"

    with pytest.raises(Exception) as excinfo:
        await get_chunks_ready(document_id)

    assert "Document chunking failed: No chunks produced" in str(excinfo.value)
    mock_execute.assert_called_once()  # Only check called, insert not called
