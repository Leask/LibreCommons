import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Dict, List, Optional

import nltk

nltkReady = False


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


logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
)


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


def _clean_text(text):
    if not text:
        return ''
    return re.sub(r'\s+', ' ', text).strip()


def _strip_namespaces(xml_string):
    return re.sub(r' xmlns="[^"]+"', '', xml_string, count=1)


def _process_element_text(element):
    text = element.text or ''
    for child in element:
        child_text = _process_element_text(child)
        if child.tag == 'bold' or child.tag == 'strong':
            text += f'**{child_text}**'
        elif child.tag == 'italic' or child.tag == 'em':
            text += f'*{child_text}*'
        elif child.tag == 'sup':
            text += f'^{child_text}^'
        elif child.tag == 'sub':
            text += f'~{child_text}~'
        elif child.tag == 'ext-link':
            href = child.get(
                '{http://www.w3.org/1999/xlink}href'
            ) or child.get('href')
            if href:
                text += f'[{child_text}]({href})'
            else:
                text += child_text
        else:
            text += child_text

        if child.tail:
            text += child.tail
    return text


def _process_sec(sec_element, level=2):
    md = []
    title = sec_element.find('title')
    if title is not None:
        title_text = _process_element_text(title)
        md.append(f'{"#" * level} {title_text}\n')

    for child in sec_element:
        if child.tag == 'title':
            continue
        if child.tag == 'p':
            text = _process_element_text(child)
            if text:
                md.append(f'{text}\n')
        elif child.tag == 'sec':
            md.append(_process_sec(child, level + 1))
        elif child.tag == 'list':
            for item in child.findall('list-item'):
                p = item.find('p')
                if p is not None:
                    item_text = _process_element_text(p)
                else:
                    item_text = _process_element_text(item)
                md.append(f'- {item_text}')
            md.append('')
        elif child.tag == 'fig':
            label = child.find('label')
            caption = child.find('caption')
            label_text = (
                _process_element_text(label) if label is not None else ''
            )
            caption_text = ''
            if caption is not None:
                p = caption.find('p')
                if p is not None:
                    caption_text = _process_element_text(p)
                else:
                    caption_text = _process_element_text(caption)

            graphic = child.find('graphic')
            url = ''
            if graphic is not None:
                url = (
                    graphic.get('{http://www.w3.org/1999/xlink}href')
                    or graphic.get('href')
                    or ''
                )

            if url:
                md.append(f'\n![{label_text}: {caption_text}]({url})\n')
            else:
                md.append(f'\n> **{label_text}** {caption_text}\n')

    return '\n'.join(md)


def jats_to_markdown(xml_content: str) -> str:
    if not xml_content:
        return ''

    try:
        xml_content = re.sub(
            r' xmlns(:[a-z0-9]+)?="[^"]+"',
            '',
            xml_content,
        )
        xml_content = re.sub(r'(<|/| )[a-z0-9]+:', r'\1', xml_content)

        root = ET.fromstring(xml_content)
        md_parts = []

        article_title = root.find('.//article-title')
        if article_title is not None:
            md_parts.append(f'# {_process_element_text(article_title)}\n')

        contrib_group = root.find('.//contrib-group')
        if contrib_group is not None:
            authors = []
            for contrib in contrib_group.findall('contrib'):
                if contrib.get('contrib-type') == 'author':
                    name = contrib.find('name')
                    if name is not None:
                        surname = name.find('surname')
                        given_names = name.find('given-names')
                        s = surname.text if surname is not None else ''
                        g = given_names.text if given_names is not None else ''
                        if s or g:
                            authors.append(f'{g} {s}'.strip())
            if authors:
                md_parts.append(f'**Authors:** {", ".join(authors)}\n')

        abstract = root.find('.//abstract')
        if abstract is not None:
            md_parts.append('## Abstract\n')
            for child in abstract:
                if child.tag == 'p':
                    md_parts.append(f'{_process_element_text(child)}\n')
                elif child.tag == 'sec':
                    md_parts.append(_process_sec(child, level=3))

        body = root.find('.//body')
        if body is not None:
            for child in body:
                if child.tag == 'sec':
                    md_parts.append(_process_sec(child, level=2))
                elif child.tag == 'p':
                    md_parts.append(f'{_process_element_text(child)}\n')

        return '\n'.join(md_parts)

    except Exception as e:
        print(f'Error parsing XML: {e}')
        return f'Error converting XML to Markdown: {e}'


__all__ = [
    'chunk',
    'chunk_by_sentence',
    'extract_key_sections',
    'HeadingExtractor',
    'SectionContent',
    'jats_to_markdown',
]
