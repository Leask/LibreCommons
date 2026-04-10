import asyncio
import logging
import random
import re
from typing import List, Optional

from lib.ai import text_encode
from lib.db import execute_query
from lib.document import chunk
from lib.retrieval import generate_markdown_preview, parse_identifier


logger = logging.getLogger(__name__)

MARKDOWN_PATTERN = re.compile(r'MARKDOWN:\s*([A-Za-z0-9\.\_\-\:]+)')
MARKDOWN_EXPAND_ERROR = (
    "Sorry, I can't retrieve the paper content right now. Please try again later."
)


from lib.arxiv import (  # noqa: E402
    get_arxiv_knowledge_cutoff_date,
    get_arxiv_markdown_content,
    get_arxiv_paper_info_by_id,
)
from lib.policy_ca import (  # noqa: E402
    get_policy_ca_knowledge_cutoff_date,
    get_policy_ca_markdown_content,
    get_policy_ca_meta_by_id,
    query_policy_ca_chunks_in_document,
)
from lib.pubmed import (  # noqa: E402
    get_pubmed_article_info_by_id,
    get_pubmed_knowledge_cutoff_date,
    get_pubmed_markdown_content,
)


async def fetch_markdown_by_id_for_analysis(identifier: str):
    """Fetch markdown for a supported document source.

    Note:
        When users only need to view Markdown without analysis, DO NOT use
        this tool. Use `fetch_markdown_by_id_for_view` to obtain a
        placeholder and let subsequent post-processing expand the
        placeholder into the original Markdown text. Simply return the
        placeholder in these cases.
        ONLY use this tool when you need to analyze the Markdown content.

    Args:
        identifier: The unified document identifier in this format:
            `[SOURCE]:[ID_TYPE]:[ID]`.

    Example:
        - ID for arXiv paper: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - ID for PubMed article:
          `pubmed:hash:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy document:
          `policy_ca:doc_text_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy chunk:
          `policy_ca:chunk_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

    Returns:
        The markdown content for the target document.
    """
    _, markdown = await get_markdown_by_id(identifier, force_fetch=True)
    return markdown


async def fetch_markdown_by_id_for_view(identifier: str):
    """Fetch markdown placeholder for a supported document source.

    Note:
        When users only need to view Markdown without analysis, using this
        tool to obtain a placeholder is appropriate. Subsequent
        post-processing will then expand the placeholder into the original
        Markdown text. Simply return the placeholder in these cases. Notify
        the user that document content cannot be retrieved when this
        function returns None.

    Args:
        identifier: The unified document identifier in this format:
            `[SOURCE]:[ID_TYPE]:[ID]`.

    Example:
        - ID for arXiv paper: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - ID for PubMed article:
          `pubmed:hash:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy document:
          `policy_ca:doc_text_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy chunk:
          `policy_ca:chunk_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

    Returns:
        The markdown content placeholder for the target document.
    """
    record = await get_meta_by_id(identifier)
    return f'MARKDOWN: {record["id"]}' if record else None


async def expand_markdown_placeholders(text: str) -> str:
    if 'MARKDOWN:' not in text:
        return text
    matches = list(MARKDOWN_PATTERN.finditer(text))
    if not matches:
        return text

    placeholder_ids: list[str] = []
    for match in matches:
        placeholder_id = match.group(1).strip()
        if placeholder_id and placeholder_id not in placeholder_ids:
            placeholder_ids.append(placeholder_id)

    expanded_markdown: dict[str, str] = {}
    for placeholder_id in placeholder_ids:
        try:
            content = await fetch_markdown_by_id_for_analysis(placeholder_id)
        except Exception as exc:
            logger.exception(
                'Failed to expand markdown placeholder %s: %s',
                placeholder_id,
                exc,
            )
            return MARKDOWN_EXPAND_ERROR

        logger.info(
            'Expanded markdown for %s: %s',
            placeholder_id,
            'Success' if content else 'Failed',
        )
        if not content:
            return MARKDOWN_EXPAND_ERROR
        expanded_markdown[placeholder_id] = content

    def replace(match: re.Match) -> str:
        placeholder_id = match.group(1).strip()
        return expanded_markdown.get(placeholder_id, MARKDOWN_EXPAND_ERROR)

    expanded_text = MARKDOWN_PATTERN.sub(replace, text)
    if MARKDOWN_EXPAND_ERROR in expanded_text:
        return MARKDOWN_EXPAND_ERROR
    return expanded_text


async def get_meta_by_id(identifier: str) -> dict:
    """Fetch document meta for a given supported source document.

    Args:
        identifier: The unified document identifier in this format:
            `[SOURCE]:[ID_TYPE]:[ID]`.

    Example:
        - ID for arXiv paper: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - ID for PubMed article:
          `pubmed:hash:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy document:
          `policy_ca:doc_text_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy chunk:
          `policy_ca:chunk_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

    Returns:
        The structured metadata for the target document.
    """
    source, _, _ = parse_identifier(identifier)
    if source == 'arxiv':
        record = await get_arxiv_paper_info_by_id(identifier)
    elif source == 'pubmed':
        record = await get_pubmed_article_info_by_id(identifier)
    elif source == 'policy_ca':
        record = await get_policy_ca_meta_by_id(identifier)
    else:
        raise ValueError(f'Unsupported identifier source: {source}')
    if record is None:
        raise LookupError('Record not found')
    return record


async def get_knowledge_cutoff_date() -> dict[str, str | None]:
    """Return the latest cutoff dates for all supported sources."""
    arxiv_cutoff, pubmed_cutoff, policy_cutoff = await asyncio.gather(
        get_arxiv_knowledge_cutoff_date(),
        get_pubmed_knowledge_cutoff_date(),
        get_policy_ca_knowledge_cutoff_date(),
    )
    return {
        'arxiv_cutoff_date': arxiv_cutoff,
        'pubmed_cutoff_date': pubmed_cutoff,
        'policy_ca_cutoff_date': policy_cutoff,
    }


async def get_markdown_by_id(
    identifier: str,
    force_fetch: bool = False,
    fast: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    source, _, _ = parse_identifier(identifier)
    if source == 'arxiv':
        return await get_arxiv_markdown_content(
            identifier,
            force_fetch=force_fetch,
            fast=fast,
        )
    if source == 'pubmed':
        return await get_pubmed_markdown_content(
            identifier,
            force_fetch=force_fetch,
            fast=fast,
        )
    if source == 'policy_ca':
        return await get_policy_ca_markdown_content(
            identifier,
            force_fetch=force_fetch,
            fast=fast,
        )
    return None, None


async def get_preview_by_id(
    identifier: str,
    refresh: bool = False,
) -> Optional[str]:
    try:
        _, markdown = await get_markdown_by_id(identifier, fast=True)
        if not markdown:
            raise ValueError(f'Markdown not found for {identifier}')
        return await generate_markdown_preview(markdown, refresh=refresh)
    except Exception as exc:
        logger.exception(
            'Error generating preview for %s: %s',
            identifier,
            exc,
        )
        return 'https://webstatics.ii.inc/OGImage-final.png'


async def get_chunks_ready(
    document_id: str,
    dry_run: bool = False,
) -> bool:
    """Ensure document chunks are ready in the database.

    1. Check if chunks exist for the document_id.
    2. If not, fetch markdown, chunk it, and insert into DB.
    """
    if random.random() < 0.01 and not dry_run:
        await execute_query(
            "DELETE FROM ts_document_chunks "
            "WHERE updated_at < NOW() - INTERVAL '5 years'"
        )

    parse_identifier(document_id)
    sql_check = 'SELECT 1 FROM ts_document_chunks WHERE document_id = %s LIMIT 1'
    rows = await execute_query(sql_check, (document_id,))
    if rows and not dry_run:
        return True

    markdown = await fetch_markdown_by_id_for_analysis(document_id)
    if not markdown:
        raise Exception('Document analysis failed')

    chunks = chunk(markdown)
    if not chunks:
        raise Exception('Document chunking failed: No chunks produced')

    batch_size = 3
    embeddings = []
    for index in range(0, len(chunks), batch_size):
        batch = chunks[index:index + batch_size]
        batch_embeddings = await text_encode(batch)
        if not batch_embeddings:
            raise Exception(
                f'Failed to compute embeddings for batch {index}'
            )
        embeddings.extend(batch_embeddings)

    if len(embeddings) != len(chunks):
        raise Exception(
            'Embedding count mismatch: '
            f'{len(embeddings)} vs {len(chunks)}'
        )

    values_list = []
    placeholders = []
    for index, (content, vector) in enumerate(zip(chunks, embeddings)):
        placeholders.append('(%s, %s, %s, %s)')
        values_list.extend([document_id, index, content, vector])

    sql_insert = f"""
        INSERT INTO ts_document_chunks (
            document_id,
            chunk_id,
            content,
            vector
        )
        VALUES {','.join(placeholders)}
        ON CONFLICT (document_id, chunk_id)
        DO UPDATE SET
            content = EXCLUDED.content,
            vector = EXCLUDED.vector,
            updated_at = NOW()
    """

    if dry_run:
        logger.info(
            '[DRY RUN] Plan to execute SQL check: %s with params %s',
            sql_check,
            (document_id,),
        )
        logger.info(
            '[DRY RUN] Plan to execute SQL insert: %s... (truncated) '
            'with %s values',
            sql_insert[:200],
            len(values_list),
        )
    else:
        await execute_query(sql_insert, tuple(values_list))

    return True


async def query_chunks_in_document(
    document_id: str,
    topic_or_keyword: str,
    limit: int = 3,
) -> List[str]:
    """Query document chunks by topic description or keyword.

    Note:
        Use this tool to search within a specific document. It takes a
        document ID and a topic/keyword, then returns the most relevant
        chunks from that document.

    Args:
        document_id: The unified document identifier in this format:
            `[SOURCE]:[ID_TYPE]:[ID]`.
        topic_or_keyword: The topic description or keyword to search for.
        limit: Max number of chunks to return.

    Example:
        - document_id for arXiv paper:
          `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - document_id for PubMed article:
          `pubmed:hash:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - document_id for policy document:
          `policy_ca:doc_text_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - document_id for policy chunk:
          `policy_ca:chunk_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

    Returns:
        List of chunk contents.
    """
    source, _, _ = parse_identifier(document_id)
    if source == 'policy_ca':
        return await query_policy_ca_chunks_in_document(
            document_id,
            topic_or_keyword,
            limit=limit,
        )

    ready = await get_chunks_ready(document_id)
    if not ready:
        raise Exception('Error analyzing document.')

    query_vectors = await text_encode([topic_or_keyword], query=True)
    if not query_vectors:
        raise Exception('Error querying document.')
    query_vector = query_vectors[0]
    sql = """
        SELECT content, (vector <-> %s::vector) AS distance
        FROM ts_document_chunks
        WHERE document_id = %s
        ORDER BY distance ASC
        LIMIT %s
    """
    rows = await execute_query(sql, (query_vector, document_id, limit))
    return [row['content'] for row in rows]


__all__ = [
    'expand_markdown_placeholders',
    'fetch_markdown_by_id_for_analysis',
    'fetch_markdown_by_id_for_view',
    'get_chunks_ready',
    'get_knowledge_cutoff_date',
    'get_markdown_by_id',
    'get_meta_by_id',
    'get_preview_by_id',
    'MARKDOWN_EXPAND_ERROR',
    'MARKDOWN_PATTERN',
    'query_chunks_in_document',
]
