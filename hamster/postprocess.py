import logging


logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


async def get_document_ready(document_id: str, dry_run: bool = False) -> bool:
    """Ensure document is fully processed: chunks, sections, and embeddings.

    1. Call get_chunks_ready to ensure chunks exist.
    2. Extract sections (Introduction/Conclusion).
    3. Build source-specific embeddings.
    4. Persist section text and embeddings.
    """
    from lib.db import execute
    from lib.document import extract_key_sections
    from lib.document import (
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
    if source == 'arxiv':
        # Prepare texts for encoding
        abstract = paper_info.get('abstract', '') or abstract_new or ""
        vector_parts = []
        if abstract:
            vector_parts.append(f'Abstract\n{abstract}')
        if introduction:
            vector_parts.append(f'Introduction\n{introduction}')
        vector_text = trim_tokens(
            '\n\n'.join(vector_parts),
            limit=TEI_TOKEN_LIMIT,
        )

        if vector_text:
            paper_vector = await text_encode(vector_text)
            if not paper_vector:
                raise Exception(
                    f"Empty embedding returned for paper vector of "
                    f"{document_id}"
                )

        # Batch write to DB (ArXiv)
        # 1. Main table paper vector + introduction text
        sql_upsert_main = """
            UPDATE ts_arxiv
            SET introduction = COALESCE(NULLIF(%s, ''), introduction),
                vector = %s
            WHERE id = %s
        """

        # 2. Sections
        # Schema: id, introduction_text
        sql_upsert_sections = """
            INSERT INTO ts_arxiv_sections (id, introduction_text)
            VALUES (%s, %s)
            ON CONFLICT (id) DO UPDATE SET
                introduction_text = EXCLUDED.introduction_text
        """

        if dry_run:
            print(f"[DRY RUN] Plan for {document_id}:")
            print(
                f"  SQL Main Vector: {sql_upsert_main.strip()} "
                f"vector len={len(paper_vector) if paper_vector else 0}"
            )
            print(f"  SQL Sections: {sql_upsert_sections.strip()} params len={(len(introduction),)}")
        else:
            await execute(sql_upsert_main, (introduction, paper_vector, doc_pk))
            await execute(sql_upsert_sections, (doc_pk, introduction))
            print(f"Upserted paper vector for {document_id}")

    elif source == 'pubmed':
        # PubMed processing
        # Preferred abstract from metadata, fallback to extracted
        abstract = paper_info.get('abstract', '') or abstract_new or ""
        vector_parts = []
        if abstract:
            vector_parts.append(f'Abstract\n{abstract}')
        if introduction:
            vector_parts.append(f'Introduction\n{introduction}')
        vector_text = trim_tokens(
            '\n\n'.join(vector_parts),
            limit=TEI_TOKEN_LIMIT,
        )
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
                if abstract and introduction:
                    vector_source = 'abstract+introduction'
                elif abstract:
                    vector_source = 'abstract'
                else:
                    vector_source = 'introduction'
                print(
                    f"  SQL Main Vector: "
                    f"{sql_upsert_main_vector.strip()} "
                    f"vector len={len(paper_vector)} source={vector_source}"
                )
            else:
                await execute(sql_upsert_main_vector, (paper_vector, doc_pk))
                print(f"Upserted paper vector for {document_id}")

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

    return True
