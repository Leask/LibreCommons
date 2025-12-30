from lib.psql import execute
from services.api.lib.shared import text_encode, parse_identifier
from services.api.lib.extraction import extract_key_sections
from services.api.lib.iic_agent import get_chunks_ready, fetch_markdown_by_id_for_analysis, get_meta_by_id


async def get_document_ready(document_id: str) -> bool:
    """Ensure document is fully processed: chunks, sections, and embeddings.

    1. Call get_chunks_ready to ensure chunks exist.
    2. Extract sections (Introduction/Conclusion).
    3. Compute and upsert Introduction embedding.
    4. Compute and upsert Abstract embedding.
    """
    # 0. Validate identifier
    source, id_type, doc_pk = parse_identifier(document_id)
    if id_type != 'id':
        raise ValueError(f"Invalid identifier type for preprocessing: {id_type} (expected 'id')")

    # 1. Fetch paper info (Abstract) check
    # If we can't get paper info, we should probably fail early as requested
    paper_info =  await get_meta_by_id(document_id)
    if not paper_info:
        raise Exception(f"Could not fetch paper info for {document_id}")

    # 2. Ensure chunks are ready
    await get_chunks_ready(document_id)

    # 3. Extract sections (Introduction/Conclusion)
    # Fetch markdown for extraction (get_chunks_ready might have fetched it, but we need the content)
    # Assuming fetch_markdown_by_id_for_analysis uses caching or valid logic
    markdown = await fetch_markdown_by_id_for_analysis(document_id)
    if not markdown:
        raise Exception(f"Markdown not found for {document_id} during extraction")


    sections = extract_key_sections(markdown)
    introduction = sections.get('introduction') or ""
    conclusion = sections.get('conclusion') or ""
    print(f"Extracted sections for {document_id}: intro len={len(introduction)}, conc len={len(conclusion)}")

    if source == 'arxiv':
        intro_vector = None
        if introduction:
            intro_vector = await text_encode(introduction)
            if not intro_vector:
                raise Exception(f"Empty embedding returned for {document_id}")
            print(f"Generated embedding for introduction of {document_id}")


        # Upsert into ts_arxiv_sections
        sql_upsert = """
            INSERT INTO ts_arxiv_sections (id, introduction, conclusion)
            VALUES (%s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
                introduction = EXCLUDED.introduction,
                conclusion = EXCLUDED.conclusion
        """
        execute(sql_upsert, (doc_pk, introduction, conclusion))

        # Upsert embedding if it exists
        if intro_vector:
            sql_upsert_embed = """
                INSERT INTO ts_arxiv_embed_section_text_srv (id, introduction_vector)
                VALUES (%s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    introduction_vector = EXCLUDED.introduction_vector
            """
            execute(sql_upsert_embed, (doc_pk, intro_vector))
            print(f"Upserted introduction vector for {document_id}")

        # 4. Handle Abstract Embedding using the already fetched paper_info
        try:
            if paper_info:
                abstract = paper_info.get('abstract', '')
                if abstract:
                    abstract_vector = await text_encode(abstract)
                    if abstract_vector:
                            sql_upsert_abstract_embed = """
                            INSERT INTO ts_arxiv_embed_abstract_srv (id, vector)
                            VALUES (%s, %s)
                            ON CONFLICT (id) DO UPDATE SET
                                vector = EXCLUDED.vector
                        """
                            execute(sql_upsert_abstract_embed, (doc_pk, abstract_vector))
                            print(f"Upserted abstract vector for {document_id}")
                    else:
                            print(f"Warning: Empty embedding returned for abstract of {document_id}")
                else:
                    print(f"Warning: No abstract found for {document_id}")
        except Exception as e:
                print(f"Failed to process abstract embedding for {document_id}: {e}")
                return True

    return True
