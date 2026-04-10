from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Optional
import re
import xml.etree.ElementTree as ET


logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


def _normalize_xml(xml_content: str) -> str:
    normalized = re.sub(
        r' xmlns(:[a-z0-9]+)?="[^"]+"',
        '',
        xml_content,
    )
    return re.sub(r'(<|/| )[a-z0-9]+:', r'\1', normalized)


def _process_element_text(element: Optional[ET.Element]) -> str:
    if element is None:
        return ''

    text = element.text or ''
    for child in element:
        child_text = _process_element_text(child)
        if child.tag in ('bold', 'strong'):
            text += f'**{child_text}**'
        elif child.tag in ('italic', 'em'):
            text += f'*{child_text}*'
        elif child.tag == 'sup':
            text += f'^{child_text}^'
        elif child.tag == 'sub':
            text += f'~{child_text}~'
        elif child.tag == 'ext-link':
            href = child.get(
                '{http://www.w3.org/1999/xlink}href'
            ) or child.get('href')
            text += f'[{child_text}]({href})' if href else child_text
        else:
            text += child_text

        if child.tail:
            text += child.tail
    return text


def _paragraph_texts(element: Optional[ET.Element]) -> list[str]:
    if element is None:
        return []

    paragraphs: list[str] = []
    for paragraph in element.findall('.//p'):
        text = _process_element_text(paragraph).strip()
        if text:
            paragraphs.append(text)
    return paragraphs


def _section_to_markdown(section: ET.Element, level: int = 2) -> str:
    markdown_parts: list[str] = []
    title = section.find('title')
    if title is not None:
        markdown_parts.append(
            f'{"#" * level} {_process_element_text(title).strip()}\n'
        )

    for child in section:
        if child.tag == 'title':
            continue
        if child.tag == 'p':
            text = _process_element_text(child).strip()
            if text:
                markdown_parts.append(f'{text}\n')
        elif child.tag == 'sec':
            markdown_parts.append(_section_to_markdown(child, level + 1))
        elif child.tag == 'list':
            for item in child.findall('list-item'):
                paragraph = item.find('p')
                item_text = _process_element_text(paragraph or item).strip()
                if item_text:
                    markdown_parts.append(f'- {item_text}')
            markdown_parts.append('')
        elif child.tag == 'fig':
            label = _process_element_text(child.find('label')).strip()
            caption = _process_element_text(child.find('caption')).strip()
            graphic = child.find('graphic')
            url = ''
            if graphic is not None:
                url = (
                    graphic.get('{http://www.w3.org/1999/xlink}href')
                    or graphic.get('href')
                    or ''
                )
            if url:
                markdown_parts.append(f'\n![{label}: {caption}]({url})\n')
            else:
                markdown_parts.append(f'\n> **{label}** {caption}\n')

    return '\n'.join(markdown_parts)


def _find_named_section(
    root: ET.Element,
    *keywords: str,
) -> Optional[ET.Element]:
    body = root.find('.//body')
    if body is None:
        return None

    for section in body.findall('./sec'):
        title = _process_element_text(section.find('title')).strip().lower()
        if title and any(keyword in title for keyword in keywords):
            return section
    return None


def jats_to_markdown(xml_content: str) -> str:
    if not xml_content:
        return ''

    try:
        root = ET.fromstring(_normalize_xml(xml_content))
        markdown_parts: list[str] = []

        article_title = root.find('.//article-title')
        if article_title is not None:
            markdown_parts.append(
                f'# {_process_element_text(article_title).strip()}\n'
            )

        contrib_group = root.find('.//contrib-group')
        if contrib_group is not None:
            authors: list[str] = []
            for contrib in contrib_group.findall('contrib'):
                if contrib.get('contrib-type') != 'author':
                    continue
                name = contrib.find('name')
                if name is None:
                    continue
                surname = _process_element_text(name.find('surname')).strip()
                given = _process_element_text(name.find('given-names')).strip()
                full_name = f'{given} {surname}'.strip()
                if full_name:
                    authors.append(full_name)
            if authors:
                markdown_parts.append(f'**Authors:** {", ".join(authors)}\n')

        abstract = root.find('.//abstract')
        if abstract is not None:
            markdown_parts.append('## Abstract\n')
            for child in abstract:
                if child.tag == 'p':
                    text = _process_element_text(child).strip()
                    if text:
                        markdown_parts.append(f'{text}\n')
                elif child.tag == 'sec':
                    markdown_parts.append(_section_to_markdown(child, level=3))

        body = root.find('.//body')
        if body is not None:
            for child in body:
                if child.tag == 'sec':
                    markdown_parts.append(_section_to_markdown(child, level=2))
                elif child.tag == 'p':
                    text = _process_element_text(child).strip()
                    if text:
                        markdown_parts.append(f'{text}\n')

        return '\n'.join(markdown_parts)
    except Exception as exc:
        print(f'Error parsing XML: {exc}')
        return f'Error converting XML to Markdown: {exc}'


@dataclass
class JATSDocument:
    xml_content: str
    markdown: str
    title: str
    abstract: str
    introduction: str
    conclusion: str

    @classmethod
    def from_xml(cls, xml_content: str) -> 'JATSDocument':
        normalized_xml = _normalize_xml(xml_content)
        root = ET.fromstring(normalized_xml)

        title = _process_element_text(root.find('.//article-title')).strip()
        abstract = '\n\n'.join(_paragraph_texts(root.find('.//abstract')))

        introduction_section = _find_named_section(root, 'introduction')
        conclusion_section = _find_named_section(
            root,
            'conclusion',
            'conclusions',
        )

        introduction = '\n\n'.join(_paragraph_texts(introduction_section))
        conclusion = '\n\n'.join(_paragraph_texts(conclusion_section))

        return cls(
            xml_content=xml_content,
            markdown=jats_to_markdown(xml_content),
            title=title,
            abstract=abstract,
            introduction=introduction,
            conclusion=conclusion,
        )

    @classmethod
    def from_file(cls, xml_path: str | Path) -> 'JATSDocument':
        xml_file = Path(xml_path)
        with xml_file.open('r', encoding='utf-8') as handle:
            return cls.from_xml(handle.read())

    def get_markdown(self) -> str:
        return self.markdown

    def get_introduction(self) -> str:
        return self.introduction

    def get_conclusion(self) -> str:
        return self.conclusion


def convert_jats_document(xml_path: str | Path) -> JATSDocument:
    return JATSDocument.from_file(xml_path)


__all__ = [
    'convert_jats_document',
    'jats_to_markdown',
    'JATSDocument',
]
