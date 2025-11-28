import xml.etree.ElementTree as ET
import re


def _clean_text(text):
    if not text:
        return ""
    return re.sub(r'\s+', ' ', text).strip()


def _strip_namespaces(xml_string):
    """
    Remove XML namespaces to simplify ElementTree parsing.
    """
    return re.sub(r' xmlns="[^"]+"', '', xml_string, count=1)


def _process_element_text(element):
    """
    Extract text from an element, handling mixed content (text + child tags like <bold>).
    """
    text = element.text or ""
    for child in element:
        # Handle formatting tags
        child_text = _process_element_text(child)
        if child.tag == 'bold' or child.tag == 'strong':
            text += f"**{child_text}**"
        elif child.tag == 'italic' or child.tag == 'em':
            text += f"*{child_text}*"
        elif child.tag == 'sup':
            text += f"^{child_text}^"
        elif child.tag == 'sub':
            text += f"~{child_text}~"
        elif child.tag == 'ext-link':
            href = child.get(
                '{http://www.w3.org/1999/xlink}href') or child.get('href')
            if href:
                text += f"[{child_text}]({href})"
            else:
                text += child_text
        else:
            text += child_text

        if child.tail:
            text += child.tail
    return text


def _process_sec(sec_element, level=2):
    """
    Process a <sec> element.
    """
    md = []
    title = sec_element.find('title')
    if title is not None:
        title_text = _process_element_text(title)
        md.append(f"{'#' * level} {title_text}\n")

    for child in sec_element:
        if child.tag == 'title':
            continue
        elif child.tag == 'p':
            text = _process_element_text(child)
            if text:
                md.append(f"{text}\n")
        elif child.tag == 'sec':
            md.append(_process_sec(child, level + 1))
        elif child.tag == 'list':
            for item in child.findall('list-item'):
                p = item.find('p')
                if p is not None:
                    item_text = _process_element_text(p)
                else:
                    item_text = _process_element_text(item)
                md.append(f"- {item_text}")
            md.append("")  # Newline after list
        elif child.tag == 'fig':
            label = child.find('label')
            caption = child.find('caption')
            label_text = _process_element_text(
                label) if label is not None else ""
            caption_text = ""
            if caption is not None:
                p = caption.find('p')
                if p is not None:
                    caption_text = _process_element_text(p)
                else:
                    caption_text = _process_element_text(caption)

            # Try to find graphic url
            graphic = child.find('graphic')
            url = ""
            if graphic is not None:
                url = graphic.get(
                    '{http://www.w3.org/1999/xlink}href') or graphic.get('href') or ""

            if url:
                # Note: These URLs are often relative or internal IDs.
                # Without a base URL resolver, they might not render.
                # We'll just put the text for now.
                md.append(f"\n![{label_text}: {caption_text}]({url})\n")
            else:
                md.append(f"\n> **{label_text}** {caption_text}\n")

    return "\n".join(md)


def jats_to_markdown(xml_content: str) -> str:
    """
    Convert JATS XML string to Markdown.
    """
    if not xml_content:
        return ""

    try:
        # Strip namespaces to avoid ElementTree complexity
        # 1. Remove xmlns declarations
        xml_content = re.sub(r' xmlns(:[a-z0-9]+)?="[^"]+"', '', xml_content)
        # 2. Remove all namespace prefixes (e.g. xlink:href -> href, <ali:license> -> <license>)
        xml_content = re.sub(r'(<|/| )[a-z0-9]+:', r'\1', xml_content)

        root = ET.fromstring(xml_content)

        md_parts = []

        # Title
        article_title = root.find('.//article-title')
        if article_title is not None:
            md_parts.append(f"# {_process_element_text(article_title)}\n")

        # Authors (simplified)
        contrib_group = root.find('.//contrib-group')
        if contrib_group is not None:
            authors = []
            for contrib in contrib_group.findall('contrib'):
                if contrib.get('contrib-type') == 'author':
                    name = contrib.find('name')
                    if name is not None:
                        surname = name.find('surname')
                        given_names = name.find('given-names')
                        s = surname.text if surname is not None else ""
                        g = given_names.text if given_names is not None else ""
                        if s or g:
                            authors.append(f"{g} {s}".strip())
            if authors:
                md_parts.append(f"**Authors:** {', '.join(authors)}\n")

        # Abstract
        abstract = root.find('.//abstract')
        if abstract is not None:
            md_parts.append("## Abstract\n")
            for child in abstract:
                if child.tag == 'p':
                    md_parts.append(f"{_process_element_text(child)}\n")
                elif child.tag == 'sec':
                    md_parts.append(_process_sec(child, level=3))

        # Body
        body = root.find('.//body')
        if body is not None:
            for child in body:
                if child.tag == 'sec':
                    md_parts.append(_process_sec(child, level=2))
                elif child.tag == 'p':
                    md_parts.append(f"{_process_element_text(child)}\n")

        return "\n".join(md_parts)

    except Exception as e:
        print(f"Error parsing XML: {e}")
        return f"Error converting XML to Markdown: {e}"
