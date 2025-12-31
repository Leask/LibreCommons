from lib.psql import execute
from services.api.lib.shared import text_encode, parse_identifier
from services.api.lib.extraction import extract_key_sections
from services.api.lib.iic_agent import get_chunks_ready, fetch_markdown_by_id_for_analysis, get_meta_by_id


async def get_document_ready(document_id: str, dry_run: bool = False) -> bool:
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

    intro_vector = None
    methods_vector = None
    results_vector = None
    discussion_vector = None
    conclusion_vector = None
    abstract_vector = None

    if source == 'arxiv':
        # Prepare texts for encoding
        abstract = paper_info.get('abstract', '') or ""

        if introduction:
            intro_vector = await text_encode(introduction)
            if not intro_vector:
                raise Exception(f"Empty embedding returned for introduction of {document_id}")

        if abstract:
            abstract_vector = await text_encode(abstract)
            if not abstract_vector:
                raise Exception(f"Empty embedding returned for abstract of {document_id}")

        if introduction and not intro_vector:
            raise Exception(f"Empty embedding returned for introduction of {document_id}")

        if abstract and not abstract_vector:
            raise Exception(f"Empty embedding returned for abstract of {document_id}")

        # Batch write to DB (ArXiv)
        # 1. Sections
        # Schema: id, introduction_text
        sql_upsert_sections = """
            INSERT INTO ts_arxiv_sections (id, introduction_text)
            VALUES (%s, %s)
            ON CONFLICT (id) DO UPDATE SET
                introduction_text = EXCLUDED.introduction_text
        """

        # 2. Helper for vector updates
        sql_upsert_intro_embed = None
        intro_embed_params = None
        if intro_vector:
            sql_upsert_intro_embed = """
                INSERT INTO ts_arxiv_embed_section_text_srv (id, introduction_vector)
                VALUES (%s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    introduction_vector = EXCLUDED.introduction_vector
            """
            intro_embed_params = (doc_pk, intro_vector)

        sql_upsert_abstract_embed = None
        abstract_embed_params = None
        if abstract_vector:
            sql_upsert_abstract_embed = """
                INSERT INTO ts_arxiv_embed_abstract_srv (id, vector)
                VALUES (%s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    vector = EXCLUDED.vector
            """
            abstract_embed_params = (doc_pk, abstract_vector)

        if dry_run:
            print(f"[DRY RUN] Plan for {document_id}:")
            print(f"  SQL Sections: {sql_upsert_sections.strip()} params len={(len(introduction),)}")
            if sql_upsert_intro_embed:
                print(f"  SQL Intro Embed: {sql_upsert_intro_embed.strip()} vector len={len(intro_vector) if intro_vector else 0}")
            if sql_upsert_abstract_embed:
                print(f"  SQL Abstract Embed: {sql_upsert_abstract_embed.strip()} vector len={len(abstract_vector) if abstract_vector else 0}")
        else:
            execute(sql_upsert_sections, (doc_pk, introduction))
            if sql_upsert_intro_embed:
                execute(sql_upsert_intro_embed, intro_embed_params)
                print(f"Upserted introduction vector for {document_id}")
            if sql_upsert_abstract_embed:
                execute(sql_upsert_abstract_embed, abstract_embed_params)
                print(f"Upserted abstract vector for {document_id}")

    elif source == 'pubmed':
        # PubMed processing
        # Preferred abstract from metadata, fallback to extracted
        abstract = paper_info.get('abstract', '') or abstract_new or ""

        # Encode sections individually
        if introduction:
            intro_vector = await text_encode(introduction)
            if not intro_vector:
                print(f"Warning: Empty embedding returned for introduction of {document_id}")

        if methods:
            methods_vector = await text_encode(methods)
            if not methods_vector:
                 print(f"Warning: Empty embedding returned for methods of {document_id}")

        if results:
            results_vector = await text_encode(results)
            if not results_vector:
                 print(f"Warning: Empty embedding returned for results of {document_id}")

        if discussion:
            discussion_vector = await text_encode(discussion)
            if not discussion_vector:
                 print(f"Warning: Empty embedding returned for discussion of {document_id}")

        if conclusion:
            conclusion_vector = await text_encode(conclusion)
            if not conclusion_vector:
                 print(f"Warning: Empty embedding returned for conclusion of {document_id}")

        if abstract:
            abstract_vector = await text_encode(abstract)
            if not abstract_vector:
                 print(f"Warning: Empty embedding returned for abstract of {document_id}")

        # Batch write to DB (PubMed)
        # 1. Abstract Text (mv_pubmed_article_abstracts - materialized view acting as cache)
        if abstract:
            sql_upsert_abstract_text = """
                INSERT INTO pubmed.mv_pubmed_article_abstracts (article_id, abstract_text)
                VALUES (%s, %s)
                ON CONFLICT (article_id) DO UPDATE SET
                    abstract_text = EXCLUDED.abstract_text
            """

            if dry_run:
                 print(f"  SQL Abstract Text: {sql_upsert_abstract_text.strip()} params len={(len(abstract),)}")
            else:
                execute(sql_upsert_abstract_text, (doc_pk, abstract))
                print(f"Upserted abstract text for {document_id}")

        # 2. Introduction Text (mv_pubmed_article_introductions)
        if introduction:
            sql_upsert_intro_text = """
                INSERT INTO pubmed.mv_pubmed_article_introductions (article_id, introduction_text)
                VALUES (%s, %s)
                ON CONFLICT (article_id) DO UPDATE SET
                    introduction_text = EXCLUDED.introduction_text
            """

            if dry_run:
                 print(f"  SQL Intro Text: {sql_upsert_intro_text.strip()} params len={(len(introduction),)}")
            else:
                execute(sql_upsert_intro_text, (doc_pk, introduction))
                print(f"Upserted introduction text for {document_id}")

        # 3. Abstract Embedding (ts_pubmed_embed_abstract_srv)
        # Schema: article_id, vector
        if abstract_vector:
            sql_upsert_abstract_embed = """
                INSERT INTO pubmed.ts_pubmed_embed_abstract_srv (article_id, vector)
                VALUES (%s, %s)
                ON CONFLICT (article_id) DO UPDATE SET
                    vector = EXCLUDED.vector
            """

            if dry_run:
                 print(f"  SQL Abstract Embed: {sql_upsert_abstract_embed.strip()} vector len={len(abstract_vector)}")
            else:
                execute(sql_upsert_abstract_embed, (doc_pk, abstract_vector))
                print(f"Upserted abstract embedding for {document_id}")

    return True


# pubmed.ts_pubmed_articles
# pubmed.mv_pubmed_article_categories
# pubmed.mv_pubmed_article_pub_date
# pubmed.ts_pubmed_article_counts
# pubmed.ts_pubmed_embed_body_sections_srv
# pubmed.ts_pubmed_journals
# pubmed.ts_pubmed_article_body_sections
# pubmed.ts_pubmed_article_authors_raw
