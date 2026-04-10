import asyncio
import logging
import os
import random
import re
from dataclasses import dataclass
from typing import Dict, List, Optional

import nltk


logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


nltkReady = False


def assert_id(value) -> str:
    value = str(value)
    if re.match(r'^[a-zA-Z0-9\.\-\_\:]*$', value) is None:
        raise ValueError(f'Invalid document id: {value}')
    return value


def init():
    global nltkReady
    if not nltkReady:
        nltk.download('punkt_tab')
        nltkReady = True


def chunk_by_sentence(document):
    init()
    return nltk.sent_tokenize(document)


def chunk(document, size=1024, overlap=1, join=True):
    chunks, maxLen = [], int(size / 3)
    sentences = chunk_by_sentence(document)
    for i in range(len(sentences)):
        subs = []
        if len(sentences[i]) > maxLen:
            for word in re.split(r'\s+', sentences[i]):
                if len(subs) and len(subs[-1]) + 1 + len(word) < maxLen:
                    subs[-1] += f' {word}'
                else:
                    subs.append(word)
        else:
            subs.append(sentences[i])
        for j in range(len(subs)):
            if len(chunks) and len(' '.join(chunks[-1])) + len(subs[j]) < size:
                chunks[-1].append(subs[j])
            else:
                chunks.append(
                    (chunks[-1][-overlap:] if len(chunks) else []) + [subs[j]]
                )
    return [' '.join(chunk) for chunk in chunks] if join else chunks

@dataclass
class SectionContent:
    abstract: Optional[str] = None
    introduction: Optional[str] = None
    methods: Optional[str] = None
    results: Optional[str] = None
    discussion: Optional[str] = None
    conclusion: Optional[str] = None


class HeadingExtractor:
    def __init__(self):
        self.abstract_pattern = re.compile(
            r'^#+\s*Abstract\s*$',
            re.IGNORECASE | re.MULTILINE,
        )
        self.intro_pattern = re.compile(
            r'^#+\s*(?:1\.?|I\.?)?\s*Introduction\s*$',
            re.IGNORECASE | re.MULTILINE,
        )
        self.methods_pattern = re.compile(
            (
                r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*'
                r'(?:Methods?|Methodology|Materials?\s*(?:and|&)'
                r'\s*Methods?|Experimental)\s*$'
            ),
            re.IGNORECASE | re.MULTILINE,
        )
        self.results_pattern = re.compile(
            r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*(?:Results?|Findings)\s*$',
            re.IGNORECASE | re.MULTILINE,
        )
        self.discussion_pattern = re.compile(
            (
                r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*'
                r'(?:Discussion|Results?\s*(?:and|&)\s*Discussion)\s*$'
            ),
            re.IGNORECASE | re.MULTILINE,
        )
        self.conclusion_pattern = re.compile(
            (
                r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*'
                r'(?:Conclusion|Conclusions|Discussion\s*(?:and|&)'
                r'\s*Conclusion|Summary|Concluding\s*Remarks)\s*$'
            ),
            re.IGNORECASE | re.MULTILINE,
        )
        self.header_pattern = re.compile(r'^#+\s+.*$', re.MULTILINE)

    def extract_sections(self, markdown_text: str) -> SectionContent:
        if not markdown_text:
            return SectionContent()

        intro_text = self._extract_specific_section(
            markdown_text, self.intro_pattern
        )
        methods_text = self._extract_specific_section(
            markdown_text, self.methods_pattern
        )
        results_text = self._extract_specific_section(
            markdown_text, self.results_pattern
        )
        discussion_text = self._extract_specific_section(
            markdown_text, self.discussion_pattern
        )
        conclusion_text = self._extract_specific_section(
            markdown_text, self.conclusion_pattern
        )
        abstract_text = self._extract_specific_section(
            markdown_text, self.abstract_pattern
        )

        return SectionContent(
            abstract=abstract_text,
            introduction=intro_text,
            methods=methods_text,
            results=results_text,
            discussion=discussion_text,
            conclusion=conclusion_text,
        )

    def _extract_specific_section(
        self,
        text: str,
        pattern: re.Pattern,
    ) -> Optional[str]:
        match = pattern.search(text)
        if not match:
            return None

        start_index = match.end()
        next_header_match = self.header_pattern.search(text, pos=start_index)

        if next_header_match:
            end_index = next_header_match.start()
            section_content = text[start_index:end_index]
        else:
            section_content = text[start_index:]

        return section_content.strip()


def extract_key_sections(markdown_text: str) -> Dict[str, Optional[str]]:
    extractor = HeadingExtractor()
    sections = extractor.extract_sections(markdown_text)

    return {
        'abstract': sections.abstract,
        'introduction': sections.introduction,
        'methods': sections.methods,
        'results': sections.results,
        'discussion': sections.discussion,
        'conclusion': sections.conclusion,
    }


class DocumentToMarkdownConverter:
    '''Base class for document-to-Markdown converters.'''

    def __init__(self):
        self.response = None
        self.markdown = None

    @property
    def supports_images(self):
        return False

    def convert(self, pdf_path):
        raise NotImplementedError('Subclasses must implement convert()')

    def save_response(self, save_dir):
        raise NotImplementedError('Subclasses must implement save_response()')

    @classmethod
    def load_response(cls, save_dir):
        raise NotImplementedError('Subclasses must implement load_response()')

    def extract_images(self, save_dir, prefix=''):
        raise NotImplementedError(
            'Subclasses must implement extract_images()'
        )

    def get_markdown(self, saved_images=None):
        if not saved_images:
            return self.markdown

        first_image_path = list(saved_images.values())[0]
        save_dir = os.path.dirname(os.path.dirname(first_image_path))
        print(
            'Updating markdown with '
            f'{len(saved_images)} image references (save_dir: {save_dir})'
        )
        return update_markdown_image_references(
            self.markdown,
            saved_images,
            save_dir,
        )


def update_markdown_image_references(markdown, saved_images, save_dir):
    '''Update markdown to reference saved image files.'''
    if not saved_images:
        print('No images to update in markdown')
        return markdown

    print(f'Markdown starts with: {markdown[:100]}')
    print(f"Saved images: {', '.join(saved_images.keys())}")

    image_basenames = {}
    processed_basenames = set()
    for img_id, img_path in saved_images.items():
        basename = os.path.basename(img_id)
        image_basenames[basename] = img_path
        if basename in processed_basenames:
            continue
        processed_basenames.add(basename)
        possible_refs = [
            basename,
            f'images/{basename}',
            f'/{basename}',
        ]
        if any(ref in markdown for ref in possible_refs):
            print(f'Found reference to {basename} in markdown')
        else:
            print(
                f'WARNING: Image {basename} was saved but not found in markdown'
            )

    updated_markdown = markdown
    for img_id in image_basenames.keys():
        ref_pattern = f'![]({img_id})'
        if ref_pattern in updated_markdown:
            print(f'Updating empty alt text reference to {img_id}')
            updated_markdown = updated_markdown.replace(
                ref_pattern,
                f'![{img_id}]({img_id})',
            )

        pattern = r'!\[(.*?)\]\(' + re.escape(img_id) + r'\)'
        matches = re.findall(pattern, updated_markdown)
        if matches:
            print(f'Found {len(matches)} references to {img_id} with alt text')

    def clean_unicode(text):
        try:
            text.encode('utf-8')
            return text
        except UnicodeEncodeError:
            return re.sub(r'[\ud800-\udfff]', '', text)

    markdown = clean_unicode(markdown)
    updated_markdown = clean_unicode(updated_markdown)

    original_path = os.path.join(save_dir, 'original_markdown.md')
    with open(original_path, 'w', encoding='utf-8') as f:
        f.write(markdown)

    markdown_path = os.path.join(save_dir, 'markdown_with_images.md')
    with open(markdown_path, 'w', encoding='utf-8') as f:
        f.write(updated_markdown)

    if markdown != updated_markdown:
        print('Markdown was updated with proper image references')
    else:
        print('No changes needed to markdown - references are already correct')

    html_markdown = markdown
    for img_id in image_basenames.keys():
        pattern = r'!\[(.*?)\]\(' + re.escape(img_id) + r'\)'
        html_img = (
            f'<img src="{img_id}" alt="{img_id}" style="max-width:100%;">'
        )
        html_markdown = re.sub(pattern, html_img, html_markdown)

    html_path = os.path.join(save_dir, 'markdown_html_images.md')
    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(html_markdown)
    print(f'Created HTML version of markdown at {html_path}')

    return updated_markdown


MARKDOWN_PATTERN = re.compile(r'MARKDOWN:\s*([A-Za-z0-9\.\_\-\:]+)')
MARKDOWN_EXPAND_ERROR = (
    "Sorry, I can't retrieve the paper content right now. Please try again later."
)


async def fetch_markdown_by_id_for_analysis(identifier: str):
    _, markdown = await get_markdown_by_id(identifier, force_fetch=True)
    return markdown


async def fetch_markdown_by_id_for_view(identifier: str):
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
            print(
                '⚠️ Failed to expand markdown placeholder '
                f'{placeholder_id}: {exc}'
            )
            return MARKDOWN_EXPAND_ERROR

        print(
            f'ℹ️ Expanded markdown for {placeholder_id}:',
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
    from lib.arxiv import get_arxiv_paper_info_by_id
    from lib.policy_ca import get_policy_ca_meta_by_id
    from lib.pubmed import get_pubmed_article_info_by_id
    from lib.retrieval import parse_identifier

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
    from lib.arxiv import get_arxiv_knowledge_cutoff_date
    from lib.policy_ca import get_policy_ca_knowledge_cutoff_date
    from lib.pubmed import get_pubmed_knowledge_cutoff_date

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
    from lib.arxiv import get_arxiv_markdown_content
    from lib.policy_ca import get_policy_ca_markdown_content
    from lib.pubmed import get_pubmed_markdown_content
    from lib.retrieval import parse_identifier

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
    from lib.retrieval import generate_markdown_preview

    try:
        _, markdown = await get_markdown_by_id(identifier, fast=True)
        if not markdown:
            raise ValueError(f'Markdown not found for {identifier}')
        return await generate_markdown_preview(markdown, refresh=refresh)
    except Exception as exc:
        print(f'Error generating preview for {identifier}: {exc}')
        return 'https://webstatics.ii.inc/OGImage-final.png'


async def get_chunks_ready(
    document_id: str,
    dry_run: bool = False,
) -> bool:
    from lib.db import execute_query
    from lib.ai import text_encode
    from lib.retrieval import parse_identifier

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
        print(
            f'[DRY RUN] Plan to execute SQL check: {sql_check} '
            f'with params {(document_id,)}'
        )
        print(
            '[DRY RUN] Plan to execute SQL insert: '
            f'{sql_insert[:200]}... (truncated) with {len(values_list)} values'
        )
    else:
        await execute_query(sql_insert, tuple(values_list))

    return True


async def query_chunks_in_document(
    document_id: str,
    topic_or_keyword: str,
    limit: int = 3,
) -> List[str]:
    from lib.db import execute_query
    from lib.ai import text_encode
    from lib.policy_ca import query_policy_ca_chunks_in_document
    from lib.retrieval import parse_identifier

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
    'DocumentToMarkdownConverter',
    'assert_id',
    'chunk',
    'chunk_by_sentence',
    'expand_markdown_placeholders',
    'extract_key_sections',
    'fetch_markdown_by_id_for_analysis',
    'fetch_markdown_by_id_for_view',
    'get_chunks_ready',
    'get_knowledge_cutoff_date',
    'get_markdown_by_id',
    'get_meta_by_id',
    'get_preview_by_id',
    'HeadingExtractor',
    'MARKDOWN_EXPAND_ERROR',
    'MARKDOWN_PATTERN',
    'query_chunks_in_document',
    'SectionContent',
    'update_markdown_image_references',
]
