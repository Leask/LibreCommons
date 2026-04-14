import logging

from lib.stage import (
    DOCUMENT_STAGE_EMBEDDED,
    DOCUMENT_STAGE_FETCHED,
    DOCUMENT_STAGE_PARSED,
)


logger = logging.getLogger(__name__)

_STAGE_TARGETS = {
    'arxiv': ('arxiv', 'id'),
    'pubmed': ('pubmed.ts_pubmed_articles', 'article_id'),
}


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


def _build_paper_vector_parts(
    title: str = '',
    abstract: str = '',
    introduction: str = '',
) -> list[str]:
    return [
        f'{label}\n{text}'
        for label, text in (
            ('Title', title),
            ('Abstract', abstract),
            ('Introduction', introduction),
        )
        if text
    ]


async def _mark_document_parsed(
    source: str,
    doc_pk: int | str,
    execute_fn,
    *,
    dry_run: bool = False,
) -> None:
    table_name, pk_field = _STAGE_TARGETS[source]
    sql = (
        f'UPDATE {table_name} '
        f'SET stage = GREATEST(stage, {DOCUMENT_STAGE_PARSED}) '
        f'WHERE {pk_field} = %s '
        f'AND stage >= {DOCUMENT_STAGE_FETCHED} '
        f'RETURNING stage'
    )
    if dry_run:
        print(f'  SQL Mark Parsed: {sql} params={(doc_pk,)}')
        return
    rows = await execute_fn(sql, (doc_pk,))
    if not rows:
        raise RuntimeError(
            f'{source}:{doc_pk} cannot transition to '
            f'stage {DOCUMENT_STAGE_PARSED}'
        )


async def _mark_document_embedded(
    source: str,
    doc_pk: int | str,
    execute_fn,
    *,
    dry_run: bool = False,
) -> None:
    table_name, pk_field = _STAGE_TARGETS[source]
    sql = (
        f'UPDATE {table_name} '
        f'SET stage = {DOCUMENT_STAGE_EMBEDDED} '
        f'WHERE {pk_field} = %s '
        f'AND stage >= {DOCUMENT_STAGE_PARSED} '
        f'AND vector IS NOT NULL '
        f'RETURNING stage'
    )
    if dry_run:
        print(f'  SQL Mark Embedded: {sql} params={(doc_pk,)}')
        return
    rows = await execute_fn(sql, (doc_pk,))
    if not rows:
        raise RuntimeError(
            f'{source}:{doc_pk} cannot transition to '
            f'stage {DOCUMENT_STAGE_EMBEDDED}: vector is required'
        )


async def get_document_ready(document_id: str, dry_run: bool = False) -> bool:
    """Ensure document is fully processed: chunks, sections, and embeddings.

    1. Call get_chunks_ready to ensure chunks exist.
    2. Extract sections (Introduction/Conclusion).
    3. Build source-specific embeddings.
    4. Persist section text and embeddings.
    """
    from lib.db import execute
    from lib.document import extract_key_sections
    from lib.tools import (
        fetch_markdown_by_id_for_analysis,
        get_chunks_ready,
        get_meta_by_id,
    )
    from lib.ai import TEI_TOKEN_LIMIT, text_encode, trim_tokens
    from lib.retrieval import (
        parse_identifier,
    )

    # 0. Validate identifier
    source, id_type, doc_pk = parse_identifier(document_id)
    if id_type != 'id':
        raise ValueError(f"Invalid identifier type for preprocessing: {id_type} (expected 'id')")

    # 1. Fetch paper info (Abstract) check
    # If we can't get paper info, we should probably fail early as requested
    paper_info = await get_meta_by_id(document_id)
    if not paper_info:
        raise Exception(f"Could not fetch paper info for {document_id}")

    # 2. Ensure chunks are ready
    await get_chunks_ready(document_id, dry_run=dry_run)

    # 3. Extract sections (Introduction/Conclusion)
    # Fetch markdown for extraction (get_chunks_ready might have fetched it, but we need the content)
    # Assuming fetch_markdown_by_id_for_analysis uses caching or valid logic
    markdown = await fetch_markdown_by_id_for_analysis(document_id)
    if not markdown:
        raise Exception(f"Markdown not found for {document_id} during extraction")

    sections = extract_key_sections(markdown)
    abstract_new = sections.get('abstract') or ""
    introduction = sections.get('introduction') or ""
    methods = sections.get('methods') or ""
    results = sections.get('results') or ""
    discussion = sections.get('discussion') or ""
    conclusion = sections.get('conclusion') or ""
    print(f"Extracted sections for {document_id}: intro={len(introduction)}, methods={len(methods)}, results={len(results)}, discussion={len(discussion)}, conc={len(conclusion)}")
    # print(f"DEBUG: paper_info abstract: {bool(paper_info.get('abstract'))}, length: {len(paper_info.get('abstract', '') or '')}")
    # print(f"DEBUG: extracted abstract section: {bool(sections.get('abstract'))}, length: {len(sections.get('abstract') or '')}")
    paper_vector = None
    title = paper_info.get('title', '') or ""
    abstract = paper_info.get('abstract', '') or abstract_new or ""
    vector_parts = _build_paper_vector_parts(
        title=title,
        abstract=abstract,
        introduction=introduction,
    )
    vector_text = trim_tokens(
        '\n'.join(vector_parts),
        limit=TEI_TOKEN_LIMIT,
    ) if vector_parts else ''

    if source == 'arxiv':
        sql_upsert_intro = """
            UPDATE arxiv
            SET introduction = COALESCE(NULLIF(%s, ''), introduction)
            WHERE id = %s
        """
        if dry_run:
            print(f"[DRY RUN] Plan for {document_id}:")
            print(f"  SQL Main Intro: {sql_upsert_intro.strip()}")
            await _mark_document_parsed(
                source,
                doc_pk,
                execute,
                dry_run=True,
            )
        else:
            await execute(sql_upsert_intro, (introduction, doc_pk))
            await _mark_document_parsed(source, doc_pk, execute)

        if vector_text:
            paper_vector = await text_encode(vector_text)
            if not paper_vector:
                raise Exception(
                    f"Empty embedding returned for paper vector of "
                    f"{document_id}"
                )

        if paper_vector:
            sql_upsert_vector = """
                UPDATE arxiv
                SET vector = %s
                WHERE id = %s
            """
            if dry_run:
                vector_source = '+'.join(
                    part.split('\n', 1)[0].lower() for part in vector_parts
                )
                print(
                    f"  SQL Main Vector: "
                    f"{sql_upsert_vector.strip()} "
                    f"vector len={len(paper_vector)} source={vector_source}"
                )
                await _mark_document_embedded(
                    source,
                    doc_pk,
                    execute,
                    dry_run=True,
                )
            else:
                await execute(sql_upsert_vector, (paper_vector, doc_pk))
                await _mark_document_embedded(source, doc_pk, execute)
                print(f"Upserted paper vector for {document_id}")
        elif dry_run:
            print(
                f"  SQL Main Vector: skipped; no vector text for "
                f"{document_id}"
            )

    elif source == 'pubmed':
        # PubMed processing
        # 5. Body Sections Text (ts_pubmed_article_body_sections)
        # Schema: section_id (auto), article_id, sec_class, sec_type, sec_id, title, text, depth, order_no, path, origin, created_at
        sections_data = [
            ('introduction', introduction),
            ('methods', methods),
            ('results', results),
            ('discussion', discussion),
            ('conclusion', conclusion)
        ]

        valid_sections = [(name, content) for name, content in sections_data if content]

        if valid_sections:
            # First, delete existing sections to avoid duplicates/stale data (assuming full refresh)
            sql_delete_sections = "DELETE FROM pubmed.ts_pubmed_article_body_sections WHERE article_id = %s"

            # Prepare Insert Values
            insert_values = []
            for idx, (name, content) in enumerate(valid_sections, start=1):
                # Mapping:
                # sec_class = name
                # sec_type = name
                # sec_id = str(idx) # Using string as per schema character varying
                # title = name.capitalize()
                # text = content
                # depth = 0
                # order_no = idx
                # path = '0'
                # origin = content
                insert_values.append((
                    doc_pk,
                    name,
                    name,
                    str(idx),
                    name.capitalize(),
                    content,
                    0,
                    idx,
                    '0',
                    'none'
                ))

            sql_insert_sections = """
                INSERT INTO pubmed.ts_pubmed_article_body_sections
                (article_id, sec_class, sec_type, sec_id, title, text, depth, order_no, path, origin)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """

            if dry_run:
                print(f"  SQL Delete Sections: {sql_delete_sections.strip()} params={(doc_pk,)}")
                print(f"  SQL Insert Sections: {sql_insert_sections.strip()} count={len(insert_values)}")
                # Print first one as sample
                if insert_values:
                    for v in insert_values:
                        print(f"  Insert Params: {v}")
            else:
                await execute(sql_delete_sections, (doc_pk,))
                # Batch insert
                # The shared DB execute helper supports batch=True when values
                # is a list of tuples.
                await execute(sql_insert_sections, insert_values, batch=True)
                print(f"Inserted {len(insert_values)} body sections for {document_id}")

            # [NEW] ts_pubmed_article_introductions
            if introduction:
                sql_intro = """
                INSERT INTO pubmed.ts_pubmed_article_introductions (article_id, introduction_text)
                VALUES (%s, %s)
                ON CONFLICT (article_id) DO UPDATE SET introduction_text = EXCLUDED.introduction_text
                """
                if dry_run:
                    print(f"  SQL Insert Introduction: {sql_intro.strip()} len={len(introduction)}")
                else:
                    await execute(sql_intro, (doc_pk, introduction))
                    print(f"Upserted introduction for {document_id}")

        await _mark_document_parsed(source, doc_pk, execute, dry_run=dry_run)

        if vector_text:
            paper_vector = await text_encode(
                vector_text
            )
            if not paper_vector:
                print(
                    f"Warning: Empty embedding returned for paper vector "
                    f"of {document_id}"
                )

        if paper_vector:
            sql_upsert_main_vector = """
                UPDATE pubmed.ts_pubmed_articles
                SET vector = %s
                WHERE article_id = %s
            """

            if dry_run:
                vector_source = '+'.join(
                    part.split('\n', 1)[0].lower() for part in vector_parts
                )
                print(
                    f"  SQL Main Vector: "
                    f"{sql_upsert_main_vector.strip()} "
                    f"vector len={len(paper_vector)} source={vector_source}"
                )
                await _mark_document_embedded(
                    source,
                    doc_pk,
                    execute,
                    dry_run=True,
                )
            else:
                await execute(sql_upsert_main_vector, (paper_vector, doc_pk))
                await _mark_document_embedded(source, doc_pk, execute)
                print(f"Upserted paper vector for {document_id}")
        elif dry_run:
            print(
                f"  SQL Main Vector: skipped; no vector text for "
                f"{document_id}"
            )

    return True
