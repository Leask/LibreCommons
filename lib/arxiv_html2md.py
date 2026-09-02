from __future__ import annotations

import base64
import hashlib
import html as html_lib
import json
import logging
import os
import re
import textwrap
import time
import unicodedata
from typing import Awaitable, Callable, Optional, Sequence, Union
from urllib.parse import unquote_to_bytes, urljoin, urlsplit

from bs4 import BeautifulSoup, NavigableString
from markdownify import markdownify as html_to_markdown

from lib.ordered_executor import OrderedAsyncExecutor
from lib.retrieval import parse_identifier
from lib.upstream import FOREGROUND_PRIORITY
from lib.utilitas import fetch_async


logger = logging.getLogger(__name__)
_HTML_PARSE_EXECUTOR = OrderedAsyncExecutor('arxiv-html-parse')


def _normalize_arxiv_paper_id(paper_id: str) -> str:
    _, _, normalized = parse_identifier(f'arxiv:{paper_id}')
    return str(normalized)


ARXIV_HTML_TIMEOUT = (5.0, 45.0)
ARXIV_HTML_MAIN_SELECTORS = (
    'article.ltx_document',
    '.ltx_document',
    '.ltx_page_content article',
    '.ltx_page_content',
)
ARXIV_HTML_DROP_SELECTORS = (
    'script',
    'style',
    'noscript',
    'template',
    'iframe',
    'nav',
    'form',
    '.ltx_page_header',
    '.ltx_page_footer',
    '.ltx_role_navigation',
)
ARXIV_LATEXML_FATAL_MARKERS = (
    'Conversion to HTML had a Fatal error',
    'This document may be truncated or damaged',
)
DATA_URL_RE = re.compile(
    r'^data:(?P<mime>[^;,]+)?(?P<encoding>;base64)?,(?P<data>.*)$',
    re.IGNORECASE | re.DOTALL,
)
_ARXIV_COMMAND_BOUNDARY = '\ue000'
LATEX_SIZE_COMMAND_RE = re.compile(
    r'\\(?:tiny|scriptsize|footnotesize|small|normalsize|'
    r'large|Large|LARGE|huge|Huge)(?![A-Za-z])\s*'
)
LATEX_RAISEBOX_RE = re.compile(r'\\raisebox\{[^{}]*\}\{([^{}]*)\}')
LATEX_TEXTTT_RE = re.compile(r'\\texttt\{([^{}]*)\}')
LATEX_TEXTSC_RE = re.compile(r'\\textsc\{([^{}]*)\}')
LATEX_ARRAY_OPTION_RE = re.compile(r'\\begin\{array\}\[[^\]]*\]')
LATEX_REPEAT_ARRAY_ALIGN_RE = re.compile(
    r'\\begin\{array\}\{\*\{(\d+)\}\{([lcr])\}\}'
)
LATEX_PENALTY_RE = re.compile(r'\\penalty\s*\d+\s*')
LATEX_KERN_RE = re.compile(
    r'\\kern\s*[-+]?\d+(?:\.\d+)?\s*(?:pt|em|ex|mu|mm|cm|in)?'
)
LATEX_HSKIP_RE = re.compile(
    r'\\hskip\s*[-+]?\d+(?:\.\d+)?\s*(?:pt|em|ex|mu|mm|cm|in)?'
)
LATEX_CENTERING_RE = re.compile(r'\\(?:@add@)?centering(?![A-Za-z])')
LATEX_CONTROL_SPACE_RE = re.compile(r'(?<!\\)\\(?=\s)')
LATEX_LISTING_SET_RE = re.compile(
    r'\\lst@@@set@(?:language|numbers|frame|rulecolor)(?![A-Za-z])'
)
LATEX_ROW_SPACING_RE = re.compile(
    r'\\\\\s*\[\s*[-+]?\d+(?:\.\d+)?'
    r'(?:\s*(?:pt|em|ex|mu|mm|cm|in))?\s*\]'
)
LATEX_LOW_LEVEL_PICTURE_MARKERS = (
    r'\pgfpicture',
    r'\beginpgfpicture',
    r'\pgfsys@',
    r'\lxSVG@',
    r'\endpgfpicture',
)
LATEX_COLOR_RE = re.compile(r'\\color(?:\[[^\]]+\])?\{[^{}]*\}')
LATEX_DEFINECOLOR_RE = re.compile(
    r'\\definecolor(?:\[[^\]]+\])?\{[^{}]*\}\{[^{}]*\}\{[^{}]*\}'
)
LATEX_PGFSYS_COLOR_RE = re.compile(
    r'\\pgfsys@color@[A-Za-z]+@(?:stroke|fill)\{[^{}]*\}'
)
LATEX_TABLE_COLOR_MARKDOWN_RE = re.compile(
    r'\\(?:columncolor|rowcolor)(?:\{[^{}\n]*\}|[a-z][a-z0-9_.!:-]*)?\s*'
)
LATEX_VSKIP_RE = re.compile(
    r'\\vskip\s*[-+]?\d+(?:\.\d+)?\s*(?:pt|em|ex|mu|mm|cm|in)?'
)
LATEX_LX_CREF_RE = re.compile(r'\\lx@cref\{[^{}]*\}\{([^{}]*)\}')
LATEX_TEX_COMMENT_RE = re.compile(r'(?<!\\)%\s*')
LATEX_BRACED_SIZE_DELIMITER_RE = re.compile(
    r'\\(big|Big|bigg|Bigg|bigl|bigr|Bigl|Bigr|'
    r'biggl|biggr|Biggl|Biggr)\{([()/\[\]|.,])\}'
)
LATEX_BRACED_COMMAND_SIZE_DELIMITER_RE = re.compile(
    r'\\(big|Big|bigg|Bigg|bigl|bigr|Bigl|Bigr|'
    r'biggl|biggr|Biggl|Biggr)\{'
    r'(\\(?:lbrace|rbrace|langle|rangle|lvert|rvert|'
    r'lVert|rVert|vert|Vert|lfloor|rfloor|lceil|rceil)\s*)\}'
)
LATEX_MATHCHOICE_COLONEQQ = (
    r'\mathrel{\mathchoice{\vbox{\hbox{$\displaystyle:$}}}'
    r'{\vbox{\hbox{$\textstyle:$}}}'
    r'{\vbox{\hbox{$\scriptstyle:$}}}'
    r'{\vbox{\hbox{$\scriptscriptstyle:$}}}{=}}'
)
ARXIV_HEP_MACRO_REPLACEMENTS = {
    r'\GeV': r'\mathrm{GeV}',
    r'\TeV': r'\mathrm{TeV}',
    r'\JPsi': r'J/\psi',
    r'\MM': r'\mu^{+}\mu^{-}',
    r'\EE': r'e^{+}e^{-}',
    r'\PGm': r'\mu',
    r'\Pe': r'e',
    r'\PBp': r'B^{+}',
    r'\PBpm': r'B^{\pm}',
    r'\PBz': r'B^{0}',
    r'\PB': r'B',
    r'\PKp': r'K^{+}',
    r'\PKpm': r'K^{\pm}',
    r'\PKm': r'K^{-}',
    r'\PK': r'K',
    r'\Pp': r'p',
    r'\PW': r'W',
    r'\PGyP{2S}': r'\psi(2S)',
    r'\PGfP{1020}': r'\phi(1020)',
}
ARXIV_HEP_MACRO_RE = re.compile(
    '|'.join(
        sorted(
            (re.escape(key) for key in ARXIV_HEP_MACRO_REPLACEMENTS),
            key=len,
            reverse=True,
        )
    )
)


def _split_arxiv_version_suffix(paper_id: str) -> tuple[str, Optional[str]]:
    value = str(paper_id or '').strip().lower()
    match = re.search(r'v(\d+)$', value)
    if not match:
        return value, None
    return value[:match.start()], f'v{int(match.group(1))}'


def _normalize_arxiv_version_label(
    version: Optional[Union[int, str]],
) -> Optional[str]:
    if version is None:
        return None
    if isinstance(version, int):
        if version < 1:
            raise ValueError(f'Invalid arXiv version: {version}')
        return f'v{version}'

    value = str(version or '').strip().lower()
    if not value:
        return None
    if value.startswith('v'):
        value = value[1:]
    if not value.isdigit() or int(value) < 1:
        raise ValueError(f'Invalid arXiv version: {version}')
    return f'v{int(value)}'


def _normalize_arxiv_html_versions(
    paper_version: Optional[str],
    versions: Optional[Sequence[Union[int, str]]],
) -> list[str]:
    normalized = {}
    if paper_version:
        normalized[paper_version] = True
    if versions:
        for version in versions:
            label = _normalize_arxiv_version_label(version)
            if label:
                normalized[label] = True
    return sorted(
        normalized.keys(),
        key=lambda value: int(value[1:]),
        reverse=True,
    )


def build_arxiv_html_url(
    paper_id: str,
    version: Optional[Union[int, str]] = None,
    *,
    labs: bool = False,
) -> str:
    """Build the official arXiv HTML URL for a paper id."""
    base_id, paper_version = _split_arxiv_version_suffix(paper_id)
    base_id = _normalize_arxiv_paper_id(base_id)
    version_label = _normalize_arxiv_version_label(version) or paper_version
    suffix = version_label or ''
    host = 'ar5iv.labs.arxiv.org' if labs else 'arxiv.org'
    return f'https://{host}/html/{base_id}{suffix}'


def _iter_arxiv_html_urls(
    paper_id: str,
    versions: Optional[Sequence[Union[int, str]]],
) -> list[str]:
    base_id, paper_version = _split_arxiv_version_suffix(paper_id)
    version_labels = _normalize_arxiv_html_versions(paper_version, versions)
    urls = []
    seen = set()

    for version in version_labels:
        for labs in (False, True):
            url = build_arxiv_html_url(base_id, version, labs=labs)
            if url not in seen:
                seen.add(url)
                urls.append(url)

    for labs in (False, True):
        url = build_arxiv_html_url(base_id, labs=labs)
        if url not in seen:
            seen.add(url)
            urls.append(url)

    return urls


def _resolve_arxiv_html_base_url(soup: BeautifulSoup, source_url: str) -> str:
    base = soup.find('base')
    href = base.get('href') if base else ''
    if href:
        resolved = urljoin(source_url, href)
        return resolved if resolved.endswith('/') else f'{resolved}/'
    return source_url


def _select_arxiv_html_root(soup: BeautifulSoup):
    if is_arxiv_latexml_error_page(soup=soup):
        raise ValueError('arXiv HTML renderer returned a LaTeXML fatal page.')
    for selector in ARXIV_HTML_MAIN_SELECTORS:
        node = soup.select_one(selector)
        if node is not None and node.get_text(strip=True):
            return node
    raise ValueError('arXiv HTML page does not contain readable content.')


def is_arxiv_latexml_error_page(
    html: Optional[str] = None,
    *,
    soup: Optional[BeautifulSoup] = None,
) -> bool:
    """Return true when ar5iv/arXiv HTML is only a LaTeXML error page."""
    if soup is None:
        if not html:
            return False
        soup = BeautifulSoup(html, 'html.parser')

    error_node = soup.select_one('.ltx_ERROR')
    if error_node is not None:
        error_text = error_node.get_text(' ', strip=True)
        if any(marker in error_text for marker in ARXIV_LATEXML_FATAL_MARKERS):
            return True

    text = soup.get_text(' ', strip=True)
    return any(marker in text for marker in ARXIV_LATEXML_FATAL_MARKERS)


def is_arxiv_latexml_error_markdown(markdown: Optional[str]) -> bool:
    """Return true for cached Markdown generated from a LaTeXML error page."""
    if not markdown:
        return False
    text = re.sub(r'\s+', ' ', markdown).strip()
    if len(text) > 2000:
        return False
    return any(marker in text for marker in ARXIV_LATEXML_FATAL_MARKERS)


def _clean_arxiv_html_root(root) -> None:
    for selector in ARXIV_HTML_DROP_SELECTORS:
        for node in root.select(selector):
            node.decompose()
    if root.name != 'article':
        for node in root.select('header, footer'):
            node.decompose()

    _extract_arxiv_inline_notes(root)
    _normalize_arxiv_latexml_lists(root)
    _drop_arxiv_list_markers(root)
    _drop_arxiv_picture_tex_fallbacks(root)
    _drop_arxiv_unrenderable_images(root)

    for tag in root.find_all(True):
        for attr in ('style', 'onclick', 'onload', 'onerror'):
            if attr in tag.attrs:
                del tag.attrs[attr]


def _extract_arxiv_inline_notes(root) -> None:
    anchors = {}
    for note in list(root.select('.ltx_note')):
        content = note.select_one('.ltx_note_content')
        note_paragraph = _build_arxiv_note_paragraph(content)
        block = note.find_parent('p') or note.parent
        if note_paragraph is not None and block is not None:
            anchor = anchors.get(id(block), block)
            anchor.insert_after(note_paragraph)
            anchors[id(block)] = note_paragraph

        marker = _format_arxiv_note_marker(note)
        if marker:
            note.replace_with(NavigableString(marker))
        else:
            note.decompose()


def _build_arxiv_note_paragraph(content):
    if content is None:
        return None

    fragment = BeautifulSoup(str(content), 'html.parser')
    content_node = fragment.select_one('.ltx_note_content') or fragment
    for selector in ('.ltx_note_mark', '.ltx_tag_note', '.ltx_note_type'):
        for node in content_node.select(selector):
            node.decompose()

    text = content_node.get_text(' ', strip=True)
    text = re.sub(r'\s+([,.;:])', r'\1', text)
    if not text:
        return None

    paragraph_soup = BeautifulSoup(
        '<p class="ltx_p ltx_note_extracted"></p>',
        'html.parser',
    )
    paragraph = paragraph_soup.p
    for child in list(content_node.contents):
        paragraph.append(child.extract())
    return paragraph


def _format_arxiv_note_marker(note) -> str:
    classes = set(note.get('class') or [])
    if 'ltx_role_footnotetext' in classes:
        return ''

    marker_node = note.find('sup', class_='ltx_note_mark', recursive=False)
    marker = marker_node.get_text('', strip=True) if marker_node else ''
    marker = marker.strip()
    if not marker:
        return ''
    if marker.isdigit():
        return _unicode_arxiv_script(marker, subscript=False)
    if set(marker) == {'*'}:
        return '∗' * len(marker)
    return marker


def _drop_arxiv_picture_tex_fallbacks(root) -> None:
    for picture in list(root.select('.ltx_picture')):
        if picture.name == 'svg':
            continue
        if picture.find(True) is not None:
            continue
        text = picture.get_text(' ', strip=True)
        if _is_arxiv_picture_tex_fallback(text):
            picture.decompose()


def _is_arxiv_picture_tex_fallback(text: str) -> bool:
    compact = re.sub(r'\s+', ' ', text).strip()
    if not compact:
        return False
    return (
        compact.startswith(r'\begin{overpic}')
        and r'\end{overpic}' in compact
    )


def _drop_arxiv_unrenderable_images(root) -> None:
    unsupported_extensions = {'.eps', '.ps'}
    for tag in list(root.find_all(['img', 'source'])):
        src = tag.get('src') or ''
        classes = set(tag.get('class') or [])
        if not src.strip():
            tag.decompose()
            continue
        if 'ltx_missing_image' in classes or 'ltx_missing' in classes:
            tag.decompose()
            continue
        path = urlsplit(src).path.lower()
        if os.path.splitext(path)[1] in unsupported_extensions:
            tag.decompose()


def _normalize_arxiv_image_alt_texts(root) -> None:
    for img in root.find_all('img'):
        alt = img.get('alt')
        if alt is None:
            continue
        alt = re.sub(r'\s+', ' ', alt).strip()
        if re.fullmatch(r'\[[^\[\]\n]+\]', alt):
            alt = alt[1:-1].strip()
        img['alt'] = alt


def _is_placeholder_arxiv_image_alt(alt: Optional[str]) -> bool:
    normalized = re.sub(r'\s+', ' ', str(alt or '')).strip().lower()
    return normalized in {'', 'refer to caption', 'uncaptioned image', 'image'}


def _build_arxiv_image_alt_from_text(text: str) -> Optional[str]:
    text = re.sub(r'\s+', ' ', text).strip()
    if not text:
        return None

    match = re.match(
        r'(?i)^(figure|fig\.?|table|algorithm|listing)\s*([A-Za-z0-9.-]+)',
        text,
    )
    if match:
        label = match.group(1).lower()
        if label.startswith('fig'):
            label = 'Figure'
        else:
            label = label.capitalize()
        number = match.group(2).rstrip('.:)')
        if number:
            return f'{label} {number}'
        return label

    if len(text) <= 120:
        return text
    return f"{text[:117].rstrip()}..."


def _build_arxiv_caption_image_alt(caption) -> Optional[str]:
    if caption is None:
        return None
    return _build_arxiv_image_alt_from_text(caption.get_text(' ', strip=True))


def _looks_like_arxiv_caption_text(text: str) -> bool:
    return bool(
        re.match(
            r'(?i)^(figure|fig\.?|table|algorithm|listing)\s*[A-Za-z0-9.-]+',
            re.sub(r'\s+', ' ', text).strip(),
        )
    )


def _is_arxiv_image_only_block(node) -> bool:
    if node is None or node.name not in {'p', 'div'}:
        return False
    if not node.find('img'):
        return False
    return not node.get_text(' ', strip=True)


def _bind_arxiv_figure_image_alts(root) -> None:
    for figure in root.find_all('figure'):
        caption = figure.find('figcaption')
        alt = _build_arxiv_caption_image_alt(caption)
        if not alt:
            continue

        for img in figure.find_all('img'):
            current = img.get('alt')
            if _is_placeholder_arxiv_image_alt(current):
                img['alt'] = alt


def _bind_arxiv_adjacent_caption_image_alts(root) -> None:
    seen_blocks = set()

    for block in root.find_all(['p', 'div']):
        marker = id(block)
        if marker in seen_blocks or not _is_arxiv_image_only_block(block):
            continue

        group = [block]
        seen_blocks.add(marker)
        sibling = block.find_next_sibling()

        while sibling is not None and _is_arxiv_image_only_block(sibling):
            group.append(sibling)
            seen_blocks.add(id(sibling))
            sibling = sibling.find_next_sibling()

        if sibling is None:
            continue

        caption_text = sibling.get_text(' ', strip=True)
        if not _looks_like_arxiv_caption_text(caption_text):
            continue

        alt = _build_arxiv_image_alt_from_text(caption_text)
        if not alt:
            continue

        for image_block in group:
            for img in image_block.find_all('img'):
                current = img.get('alt')
                if _is_placeholder_arxiv_image_alt(current):
                    img['alt'] = alt


def _normalize_arxiv_latexml_lists(root) -> None:
    for node in list(root.select('.ltx_itemize, .ltx_enumerate')):
        if node.name in ('ul', 'ol'):
            continue

        items = [
            child for child in node.find_all(class_='ltx_item', recursive=False)
            if child.name is not None
        ]
        if not items:
            continue

        classes = node.get('class', [])
        ordered = 'ltx_enumerate' in classes
        list_soup = BeautifulSoup(
            '<ol></ol>' if ordered else '<ul></ul>',
            'html.parser',
        )
        list_node = list_soup.ol if ordered else list_soup.ul
        list_node['class'] = classes
        if node.get('id'):
            list_node['id'] = node['id']

        for item in items:
            item.name = 'li'
            item.attrs.pop('style', None)
            for marker in list(item.select('.ltx_tag_item')):
                marker.decompose()
            list_node.append(item.extract())

        node.replace_with(list_node)


def _drop_arxiv_list_markers(root) -> None:
    for tag in list(root.select('.ltx_tag_item')):
        if tag.find_parent(['li']) is not None:
            tag.decompose()


def _absolute_arxiv_html_links(root, base_url: str) -> None:
    page_url = base_url.rstrip('/')
    page_base_url = f'{page_url}/'
    parsed = urlsplit(page_url)
    path_after_html = parsed.path.split('/html/', 1)
    page_token = path_after_html[1].strip('/') if len(path_after_html) == 2 else ''
    last_segment = page_token.rsplit('/', 1)[-1]
    html_root_url = f'{parsed.scheme}://{parsed.netloc}/html/'

    for tag in root.find_all(['a', 'img', 'source']):
        attr = 'href' if tag.name == 'a' else 'src'
        value = tag.get(attr)
        if not value or value.startswith(('data:', 'mailto:', '#')):
            continue

        if (
            page_token
            and (
                value.startswith(f'{page_token}/')
                or value.startswith(f'{page_token}v')
                or (
                    last_segment
                    and (
                        value.startswith(f'{last_segment}/')
                        or value.startswith(f'{last_segment}v')
                    )
                )
            )
        ):
            tag[attr] = urljoin(html_root_url, value)
        else:
            tag[attr] = urljoin(page_base_url, value)


def _replace_arxiv_inline_svg_figures(root) -> None:
    for figure in root.select('figure.ltx_figure'):
        if figure.find('img') is not None:
            continue

        svg = figure.find('svg')
        if svg is None:
            continue
        if not _arxiv_svg_is_visible_figure(svg):
            continue

        caption = figure.find('figcaption')
        if caption is not None:
            caption.extract()
        alt = _build_arxiv_caption_image_alt(caption) or 'Figure'

        svg_markup = _serialize_arxiv_svg(svg)
        src = 'data:image/svg+xml;base64,' + base64.b64encode(
            svg_markup.encode('utf-8'),
        ).decode('ascii')

        fragment = BeautifulSoup('', 'html.parser')
        img = fragment.new_tag('img')
        img['src'] = src
        img['alt'] = alt

        figure.clear()
        figure.append(img)
        if caption is not None:
            figure.append(caption)


def _arxiv_svg_is_visible_figure(svg) -> bool:
    width = _parse_arxiv_svg_length(svg.get('width'))
    height = _parse_arxiv_svg_length(svg.get('height'))
    view_box = svg.get('viewBox') or svg.get('viewbox')

    if view_box:
        parts = [
            float(part)
            for part in re.split(r'[\s,]+', view_box.strip())
            if re.match(r'^-?\d+(?:\.\d+)?$', part)
        ]
        if len(parts) == 4:
            width = width if width is not None else abs(parts[2])
            height = height if height is not None else abs(parts[3])

    if width is None or height is None:
        return False

    return width >= 24 and height >= 24


def _parse_arxiv_svg_length(value: object) -> Optional[float]:
    if value is None:
        return None

    match = re.match(r'^\s*(-?\d+(?:\.\d+)?)', str(value))
    if not match:
        return None
    return float(match.group(1))


def _serialize_arxiv_svg(svg) -> str:
    svg_copy = BeautifulSoup(str(svg), 'xml').find('svg')
    if svg_copy is None:
        return str(svg)

    if svg_copy.has_attr('viewbox') and not svg_copy.has_attr('viewBox'):
        svg_copy['viewBox'] = svg_copy['viewbox']
        del svg_copy['viewbox']
    if not svg_copy.has_attr('xmlns'):
        svg_copy['xmlns'] = 'http://www.w3.org/2000/svg'
    if not svg_copy.has_attr('version'):
        svg_copy['version'] = '1.1'
    return str(svg_copy)


def _extract_arxiv_math_tex(math_node) -> str:
    annotation = math_node.find(
        'annotation',
        attrs={'encoding': 'application/x-tex'},
    )
    tex = annotation.get_text() if annotation else math_node.get('alttext')
    return textwrap.dedent(html_lib.unescape(str(tex or ''))).strip()


def _normalize_arxiv_math_tex(tex: str, *, display: bool) -> str:
    tex = textwrap.dedent(tex).strip()
    previous = None
    while previous != tex:
        previous = tex
        tex = html_lib.unescape(tex)
    tex = tex.replace('\xa0', ' ')
    tex = LATEX_TEX_COMMENT_RE.sub('', tex)
    tex = LATEX_CENTERING_RE.sub(' ', tex)
    tex = LATEX_SIZE_COMMAND_RE.sub('', tex)
    tex = LATEX_TEXTTT_RE.sub(r'\\mathrm{\1}', tex)
    tex = LATEX_TEXTSC_RE.sub(r'\\mathrm{\1}', tex)
    tex = LATEX_ARRAY_OPTION_RE.sub(r'\\begin{array}', tex)
    tex = LATEX_REPEAT_ARRAY_ALIGN_RE.sub(
        lambda match: (
            r'\begin{array}{'
            + match.group(2) * min(int(match.group(1)), 32)
            + '}'
        ),
        tex,
    )
    tex = LATEX_PENALTY_RE.sub('', tex)
    tex = tex.replace(r'\leavevmode', ' ')
    tex = tex.replace(r'\nobreak', ' ')
    tex = LATEX_CONTROL_SPACE_RE.sub(' ', tex)
    tex = LATEX_HSKIP_RE.sub(' ', tex)
    tex = LATEX_KERN_RE.sub('', tex)
    tex = LATEX_ROW_SPACING_RE.sub(lambda _match: r'\\', tex)
    tex = _normalize_arxiv_latexml_listing_tex(tex)
    tex = _simplify_arxiv_katex_tex(tex)
    if display:
        tex = _normalize_arxiv_aligned_rows(tex)
    return tex.strip()


def _normalize_arxiv_aligned_rows(tex: str) -> str:
    return re.sub(
        r'\\begin\{aligned\}\s*([\s\S]*?)\s*\\end\{aligned\}',
        _normalize_arxiv_aligned_match,
        tex,
    )


def _normalize_arxiv_aligned_match(match: re.Match[str]) -> str:
    rows = [
        _normalize_arxiv_aligned_row(row.strip())
        for row in re.split(r'\\\\\s*', match.group(1))
        if row.strip()
    ]
    if not rows:
        return r'\begin{aligned}\end{aligned}'
    return '\\begin{aligned}\n' + '\\\\\n'.join(rows) + '\n\\end{aligned}'


def _normalize_arxiv_aligned_row(row: str) -> str:
    relation = (
        r'=|<|>|\\leq|\\geq|\\le|\\ge|\\lt|\\gt|\\neq|\\ne|'
        r'\\approx|\\sim|\\simeq|\\equiv|\\in|\\subset|\\subseteq'
    )
    row = re.sub(
        rf'\s*&\s*({relation})\s*&\s*',
        lambda found: f' &{found.group(1)} ',
        row,
        count=1,
    )
    row = re.sub(
        rf'^\s*({relation})\s*&\s*',
        lambda found: f'&{found.group(1)} ',
        row,
        count=1,
    )
    if re.match(r'^[=+\-]', row):
        row = '{}' + row
    return row


def _normalize_arxiv_latexml_listing_tex(tex: str) -> str:
    markers = (
        r'\lstinline',
        r'\@listingGroup',
        r'\lst@@@set@',
    )
    if not any(marker in tex for marker in markers):
        return tex

    tex = LATEX_LISTING_SET_RE.sub('', tex)
    tex = _replace_arxiv_latex_two_command_args(
        tex,
        r'\@listingGroup',
        lambda _group, content: content,
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\lstinline',
        _normalize_arxiv_latexml_listing_inline_content,
    )
    tex = LATEX_LISTING_SET_RE.sub('', tex)
    tex = _replace_arxiv_latex_two_command_args(
        tex,
        r'\@listingGroup',
        lambda _group, content: content,
    )
    tex = tex.replace(r'\textunderscore', r'\_')
    return re.sub(r'[ \t]{2,}', ' ', tex).strip()


def _normalize_arxiv_latexml_listing_inline_content(content: str) -> str:
    content = _strip_wrapping_arxiv_math_braces(content)
    content = LATEX_LISTING_SET_RE.sub('', content)
    content = _replace_arxiv_latex_two_command_args(
        content,
        r'\@listingGroup',
        lambda _group, inner: inner,
    )
    content = content.replace(r'\leavevmode', ' ')
    content = content.replace(r'\nobreak', ' ')
    content = content.replace(r'\textunderscore', r'\_')
    content = LATEX_CONTROL_SPACE_RE.sub(' ', content)
    content = re.sub(r'[ \t]+', ' ', content).strip()
    return re.sub(r'\\_\s+', r'\\_', content)


def _simplify_arxiv_katex_tex(tex: str) -> str:
    tex = tex.replace(r'\|', r'\Vert ')
    tex = tex.replace(r'\>', ' ')
    tex = tex.replace(r'\begin{dcases}', r'\begin{cases}')
    tex = tex.replace(r'\end{dcases}', r'\end{cases}')
    tex = _unwrap_arxiv_latex_nary_command(
        tex,
        r'\resizebox',
        group_count=3,
        content_group=2,
    )
    tex = _unwrap_arxiv_latex_nary_command(
        tex,
        r'\scalebox',
        group_count=2,
        content_group=1,
    )
    tex = tex.replace(r'\tfrac', r'\frac')
    tex = tex.replace(r'\dfrac', r'\frac')
    tex = tex.replace(r'\mathds', r'\mathbb')
    tex = tex.replace(r'\mathbbm', r'\mathbb')
    tex = tex.replace(r'\SIUnitSymbolMicro', r'\mu')
    tex = tex.replace(r'\SIUnitSymbolOhm', r'\Omega')
    tex = tex.replace(r'\text{\times}', r'\times')
    tex = tex.replace(r'\mathdollar', r'\$')
    tex = tex.replace(r'\char35', r'\#')
    tex = re.sub(r'(?<!\\)#', r'\\#', tex)
    tex = tex.replace(r'\leavevmode', ' ')
    tex = tex.replace(r'\nobreak', ' ')
    tex = tex.replace(r'\ignorespaces', ' ')
    tex = tex.replace(r'\hfil', '')
    tex = tex.replace(r'\hfill', '')
    tex = tex.replace(r'\Coloneqq', r'\coloneqq')
    tex = tex.replace(r'\degree', r'^{\circ}')
    tex = tex.replace(r'\textdegree', r'^{\circ}')
    tex = re.sub(r'\\boldsymbol(?![A-Za-z])', r'\\mathbf', tex)
    tex = re.sub(r'\\bm(?![A-Za-z])', r'\\mathbf', tex)
    tex = re.sub(r'\\boldmath\s*([A-Za-z])', r'\\mathbf{\1}', tex)
    tex = re.sub(r'\\textbf(?![A-Za-z])', r'\\mathbf', tex)
    tex = tex.replace(r'\!', '')
    tex = re.sub(r'\\bf\s+([A-Za-z]+)', r'\\mathbf{\1}', tex)
    tex = re.sub(r'\\rm\s+([A-Za-z]+)', r'\\mathrm{\1}', tex)
    tex = re.sub(r'\\Tr(?![A-Za-z])', r'\\operatorname{Tr}', tex)
    tex = tex.replace(LATEX_MATHCHOICE_COLONEQQ, r'\coloneqq ')
    tex = _collapse_arxiv_simple_mathchoices(tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\bf',
        lambda content: rf'\mathbf{{{content}}}',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\rm',
        lambda content: rf'\mathrm{{{content}}}',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\cal',
        lambda content: rf'\mathcal{{{content}}}',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\boldmath',
        lambda content: rf'\mathbf{{{content}}}',
    )
    tex = re.sub(r'\\cal(?![A-Za-z])\s*([A-Za-z])', r'\\mathcal{\1}', tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\mbox',
        lambda content: _normalize_arxiv_boxed_inline_math(
            content,
            command=r'\mbox',
        ),
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\hbox',
        lambda content: _normalize_arxiv_boxed_inline_math(
            content,
            command=r'\hbox',
        ),
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\aas@@fstack',
        lambda content: content,
    )
    tex = _normalize_arxiv_underaccent_macros(tex)
    tex = _normalize_arxiv_hep_macros(tex)
    tex = re.sub(r'\\to(?=[A-Za-z])', r'\\to ', tex)
    tex = re.sub(r'(\\prime(?:\\prime)?)(?=\d)', r'\1 ', tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\vphantom',
        lambda _content: '',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\hphantom',
        lambda _content: '',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\phantom',
        lambda _content: '',
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\mathord',
        lambda content: content,
    )
    tex = tex.replace(r'\displaystyle', '')
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\operatorname*',
        _format_arxiv_operatorname,
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\operatorname',
        _format_arxiv_operatorname,
    )
    tex = re.sub(
        r'\\mathrm\{(sin|cos|tan|log|ln|exp|min|max|sup|inf)\}',
        lambda match: '\\' + match.group(1),
        tex,
    )
    tex = re.sub(
        r'\\begin\{subarray\}\{[clr]\}([\s\S]*?)\\end\{subarray\}',
        lambda match: rf'\substack{{{match.group(1).strip()}}}',
        tex,
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\absolutevalue',
        lambda content: rf'\left|{content}\right|',
    )
    tex = _replace_arxiv_latex_two_command_args(
        tex,
        r'\partialderivative',
        lambda first, second: rf'\frac{{\partial {first}}}{{\partial {second}}}',
    )
    tex = LATEX_LX_CREF_RE.sub(r'\\mathrm{\1}', tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\norm',
        lambda content: rf'\left\lVert {content} \right\rVert',
    )
    tex = re.sub(
        r'(?<![_^A-Za-z])'
        r'\{\\(mathbf|mathbb|mathcal|mathtt|mathrm|mathsf)\{([^{}]+)\}\}',
        r'\\\1{\2}',
        tex,
    )
    tex = re.sub(
        r'(\\underset\{[^{}]+\})(\\(?:mathrm|operatorname|text)\{[^{}]+\})',
        r'\1{\2}',
        tex,
    )
    tex = LATEX_DEFINECOLOR_RE.sub('', tex)
    tex = LATEX_PGFSYS_COLOR_RE.sub('', tex)
    tex = LATEX_COLOR_RE.sub('', tex)
    tex = LATEX_VSKIP_RE.sub('', tex)
    tex = _normalize_arxiv_text_math_commands(tex)
    tex = _normalize_arxiv_malformed_fraction_denominators(tex)
    tex = _simplify_arxiv_fraction_slash_layout(tex)
    tex = _replace_arxiv_low_level_picture_boxes(tex)
    previous = None
    while previous != tex:
        previous = tex
        tex = re.sub(
            r'\\(?:hbox|vbox)(?:\s+to[0-9.]+pt)?\{'
            r'\s*(\\mathrm\{diagram\})\s*\}',
            r'\1',
            tex,
        )
    tex = _simplify_arxiv_tex_primitive_layout(tex)
    tex = _normalize_arxiv_size_delimiters(tex)
    tex = re.sub(r'\\(?:qty|quantity)(?=[({\[])', '', tex)
    tex = tex.replace(r'\left\lt', r'\left<')
    tex = tex.replace(r'\right\gt', r'\right>')
    tex = tex.replace(r'\llbracket', '[')
    tex = tex.replace(r'\rrbracket', ']')
    tex = tex.replace(r'\begin{cases}', r'\begin{aligned}')
    tex = tex.replace(r'\end{cases}', r'\end{aligned}')
    tex = _normalize_arxiv_brace_delimiters(tex)
    tex = _normalize_arxiv_size_delimiters(tex)
    tex = _normalize_arxiv_script_spacing(tex)
    tex = tex.replace('_{_}', r'_{\_}')
    tex = tex.replace('^{_}', r'^{\_}')
    tex = re.sub(r'(?<![A-Za-z\\])\*(?!\{)', r'\\ast ', tex)
    tex = tex.replace('<', r'\lt ')
    tex = tex.replace('>', r'\gt ')
    tex = re.sub(r'(?<!\\)\$', '', tex)
    tex = re.sub(r'[ \t]{2,}', ' ', tex)
    return re.sub(r'(?<!\\)\\\s*$', '', tex).strip()


def _normalize_arxiv_boxed_inline_math(content: str, *, command: str) -> str:
    stripped = content.strip()
    if (
        stripped.startswith('$')
        and stripped.endswith('$')
        and stripped.count('$') == 2
    ):
        inner = stripped[1:-1].strip()
        if inner:
            return inner

    inner = _strip_wrapping_arxiv_math_braces(stripped)
    inner = inner.replace(r'\leavevmode', ' ')
    inner = inner.replace(r'\nobreak', ' ')
    inner = inner.replace(r'\ignorespaces', ' ')
    inner = LATEX_CONTROL_SPACE_RE.sub(' ', inner)
    inner = re.sub(r'[ \t]{2,}', ' ', inner).strip()
    if not inner:
        return ''

    if any(
        marker in inner
        for marker in LATEX_LOW_LEVEL_PICTURE_MARKERS
    ):
        return r'\mathrm{diagram}'

    if r'\mbox' not in inner and r'\hbox' not in inner:
        return inner

    return f'{command}{{{content}}}'


def _normalize_arxiv_brace_delimiters(tex: str) -> str:
    tex = tex.replace(r'\left\{', r'\left\lbrace ')
    tex = tex.replace(r'\left\}', r'\left\rbrace ')
    tex = tex.replace(r'\right\{', r'\right\lbrace ')
    tex = tex.replace(r'\right\}', r'\right\rbrace ')
    tex = re.sub(
        r'(\\(?:big|Big|bigg|Bigg)[lr]?)\\([{}])',
        lambda match: (
            match.group(1)
            + (r'\lbrace ' if match.group(2) == '{' else r'\rbrace ')
        ),
        tex,
    )
    tex = tex.replace(r'\{', r'\lbrace ')
    tex = tex.replace(r'\}', r'\rbrace ')
    return tex


def _normalize_arxiv_size_delimiters(tex: str) -> str:
    tex = LATEX_BRACED_SIZE_DELIMITER_RE.sub(
        lambda match: rf'\{match.group(1)}{match.group(2)} ',
        tex,
    )
    return LATEX_BRACED_COMMAND_SIZE_DELIMITER_RE.sub(
        lambda match: rf'\{match.group(1)}{match.group(2).rstrip()} ',
        tex,
    )


def _normalize_arxiv_script_spacing(tex: str) -> str:
    return re.sub(r'(?:\\[,;:!])+[ \t]*(?=[_^])', '', tex)


def _normalize_arxiv_underaccent_macros(tex: str) -> str:
    tex = re.sub(
        r'\\underaccent\{\s*\\bar\s*\}\{([^{}]+)\}',
        r'\\underline{\1}',
        tex,
    )
    tex = re.sub(
        r'\\underaccent\{\s*\\bar\s*\}'
        r'(\\(?:mathbf|mathcal|mathbb|mathrm|mathsf|mathbf)?'
        r'(?:\{[^{}]+\}|[A-Za-z]+))',
        r'\\underline{\1}',
        tex,
    )
    tex = re.sub(
        r'\\(mathbf|mathcal|mathbb|mathrm|mathsf)\{'
        r'\\underline\{([^{}]+)\}\}',
        r'\\underline{\\\1{\2}}',
        tex,
    )
    return tex


def _normalize_arxiv_hep_macros(tex: str) -> str:
    def replace(match: re.Match[str]) -> str:
        macro = match.group(0)
        replacement = ARXIV_HEP_MACRO_REPLACEMENTS[macro]
        next_char = match.string[match.end():match.end() + 1]
        if next_char and next_char.isalpha() and not replacement.endswith(' '):
            return f'{replacement} '
        return replacement

    return ARXIV_HEP_MACRO_RE.sub(replace, tex)


def _format_arxiv_operatorname(content: str) -> str:
    content = content.strip()
    if re.fullmatch(
        r'\\(?:mathbb|mathcal|mathbf|mathrm|mathsf)\{[^{}]+\}',
        content,
    ):
        return content
    if re.fullmatch(r'[A-Za-z][A-Za-z0-9 ]*', content):
        return rf'\mathrm{{{content}}}'
    return content


def _replace_arxiv_latex_command_arg(tex: str, command: str, replacer) -> str:
    marker = f'{command}{{'
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(marker, index)
        if start < 0:
            parts.append(tex[index:])
            break

        parts.append(tex[index:start])
        content_start = start + len(marker)
        depth = 1
        cursor = content_start
        while cursor < len(tex) and depth:
            char = tex[cursor]
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
            cursor += 1

        if depth:
            parts.append(tex[start:])
            break

        content = tex[content_start:cursor - 1]
        parts.append(replacer(content))
        index = cursor

    return ''.join(parts)


def _replace_arxiv_latex_two_command_args(tex: str, command: str, replacer) -> str:
    marker = f'{command}{{'
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(marker, index)
        if start < 0:
            parts.append(tex[index:])
            break

        parts.append(tex[index:start])
        first_start = start + len(marker)
        first, first_end = _read_arxiv_latex_group(tex, first_start - 1)
        if first is None:
            parts.append(tex[start:])
            break

        second_start = first_end
        while second_start < len(tex) and tex[second_start].isspace():
            second_start += 1
        if second_start >= len(tex) or tex[second_start] != '{':
            parts.append(tex[start:first_end])
            index = first_end
            continue

        second, second_end = _read_arxiv_latex_group(tex, second_start)
        if second is None:
            parts.append(tex[start:])
            break

        parts.append(replacer(first, second))
        index = second_end

    return ''.join(parts)


def _read_arxiv_latex_group(
    tex: str,
    open_index: int,
) -> tuple[Optional[str], int]:
    if open_index >= len(tex) or tex[open_index] != '{':
        return None, open_index

    depth = 1
    cursor = open_index + 1
    while cursor < len(tex) and depth:
        char = tex[cursor]
        if char == '\\':
            cursor += 2
            continue
        if char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
        cursor += 1

    if depth:
        return None, open_index
    return tex[open_index + 1:cursor - 1], cursor


def _unwrap_arxiv_latex_nary_command(
    tex: str,
    command: str,
    *,
    group_count: int,
    content_group: int,
) -> str:
    marker = command
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(marker, index)
        if start < 0:
            parts.append(tex[index:])
            break

        command_end = start + len(marker)
        if (
            command_end < len(tex)
            and tex[command_end].isalpha()
        ):
            parts.append(tex[index:command_end])
            index = command_end
            continue

        parts.append(tex[index:start])
        groups = []
        cursor = command_end
        valid = True

        for _ in range(group_count):
            while cursor < len(tex) and tex[cursor].isspace():
                cursor += 1
            content, group_end = _read_arxiv_latex_group(tex, cursor)
            if content is None:
                valid = False
                break
            groups.append(content)
            cursor = group_end

        if not valid:
            parts.append(tex[start:])
            break

        inner = _strip_wrapping_arxiv_math_braces(groups[content_group])
        parts.append(inner)
        index = cursor

    return ''.join(parts)


def _normalize_arxiv_text_math_commands(tex: str) -> str:
    parts = []
    index = 0

    while index < len(tex):
        matches = [
            (tex.find(marker, index), marker)
            for marker in (r'\text{', r'\textnormal{')
        ]
        matches = [(start, marker) for start, marker in matches if start >= 0]
        if not matches:
            parts.append(tex[index:])
            break

        start, marker = min(matches, key=lambda item: item[0])
        parts.append(tex[index:start])
        content_start = start + len(marker)
        depth = 1
        cursor = content_start
        while cursor < len(tex) and depth:
            char = tex[cursor]
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
            cursor += 1

        if depth:
            parts.append(tex[start:])
            break

        content = tex[content_start:cursor - 1]
        parts.append(_format_arxiv_text_command_content(content))
        index = cursor

    return ''.join(parts)


def _split_arxiv_text_content_math_segments(
    content: str,
) -> Optional[list[tuple[str, str]]]:
    segments: list[tuple[str, str]] = []
    index = 0
    found_math = False

    while index < len(content):
        start = content.find('$', index)
        while start >= 0 and _is_escaped_markdown_char(content, start):
            start = content.find('$', start + 1)
        if start < 0:
            if index < len(content):
                segments.append(('text', content[index:]))
            break

        end = content.find('$', start + 1)
        while end >= 0 and _is_escaped_markdown_char(content, end):
            end = content.find('$', end + 1)
        if end < 0:
            return None

        if start > index:
            segments.append(('text', content[index:start]))

        body = content[start + 1:end].strip()
        if body:
            segments.append(('math', body))
            found_math = True
        index = end + 1

    return segments if found_math else None


def _leading_arxiv_text_prefix_end(content: str) -> int:
    index = 0
    last_safe = 0

    while index < len(content):
        char = content[index]
        if char == '\\':
            break
        if char in '{}_^':
            if (
                char == '{'
                and content.startswith('{}', index)
            ):
                after = index + 2
                while after < len(content) and content[after].isspace():
                    after += 1
                if after < len(content) and content[after] in '_^':
                    break
            break

        if char.isalpha():
            next_index = index + 1
            while next_index < len(content) and content[next_index].isspace():
                next_index += 1
            if next_index < len(content) and content[next_index] in '_^':
                break

        index += 1
        last_safe = index

    return last_safe


def _format_arxiv_text_command_content(content: str) -> str:
    content = _strip_wrapping_arxiv_math_braces(content)
    content = content.replace(r'\leavevmode', ' ')
    content = content.replace(r'\nobreak', ' ')
    content = content.replace(r'\ignorespaces', ' ')
    content = content.replace(r'\&', '&')
    content = content.replace('{}', '')
    content = re.sub(r'[ \t]{2,}', ' ', content).strip()
    if not content:
        return ''
    if content == r'\$':
        return r'\$'

    mixed_segments = _split_arxiv_text_content_math_segments(content)
    if mixed_segments is not None:
        parts = []
        for kind, segment in mixed_segments:
            if kind == 'text':
                if segment.strip():
                    parts.append(rf'\text{{{segment}}}')
                continue
            segment = _normalize_arxiv_math_tex(segment, display=False)
            if segment:
                parts.append(segment)
        return ''.join(parts)

    spacing_text = {r'\,', r'\:', r'\;', r'\!', r'\ '}
    match = re.match(
        r'^(.*?[-/])([A-Za-z](?:\{\})?(?:[_^][\s\S]+))$',
        content,
    )
    if match and match.group(1).strip():
        return rf'\text{{{match.group(1)}}}{match.group(2)}'

    match = re.match(
        r'^([A-Za-z][A-Za-z0-9+\-]*)(?:\{\})?((?:[_^][\s\S]+))$',
        content,
    )
    if match:
        return rf'\text{{{match.group(1)}}}{match.group(2)}'

    prefix_end = _leading_arxiv_text_prefix_end(content)
    if 0 < prefix_end < len(content):
        prefix = content[:prefix_end]
        suffix = content[prefix_end:].lstrip()
        if prefix.strip() and ' ' not in suffix:
            return rf'\text{{{prefix}}}{suffix}'

    if '\\' in content and content not in spacing_text:
        return rf'\mathrm{{{content}}}'
    return rf'\text{{{content}}}'


def _strip_arxiv_mathchoice_branch_layout(branch: str) -> str:
    current = branch.strip()
    previous = None

    while current and current != previous:
        previous = current

        if (
            current.startswith('$')
            and current.endswith('$')
            and current.count('$') == 2
        ):
            current = current[1:-1].strip()
            continue

        current = _strip_wrapping_arxiv_math_braces(current)

        match = re.match(r'^\\(?:hbox|vbox)(?:\s+to[0-9.]+pt)?\{', current)
        if match:
            open_brace = current.find('{', match.start())
            content, group_end = _read_arxiv_latex_group(current, open_brace)
            if content is not None and group_end == len(current):
                current = content.strip()
                continue

        current = current.replace(r'\displaystyle', ' ')
        current = current.replace(r'\textstyle', ' ')
        current = current.replace(r'\scriptstyle', ' ')
        current = current.replace(r'\scriptscriptstyle', ' ')
        current = LATEX_CONTROL_SPACE_RE.sub(' ', current)
        current = re.sub(r'[ \t]{2,}', ' ', current).strip()

    return current


def _collapse_arxiv_simple_mathchoices(tex: str) -> str:
    marker = r'\mathchoice'
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(marker, index)
        if start < 0:
            parts.append(tex[index:])
            break

        parts.append(tex[index:start])
        cursor = start + len(marker)
        groups = []
        valid = True

        for _ in range(4):
            while cursor < len(tex) and tex[cursor].isspace():
                cursor += 1
            content, group_end = _read_arxiv_latex_group(tex, cursor)
            if content is None:
                valid = False
                break
            groups.append(content)
            cursor = group_end

        if not valid:
            parts.append(tex[start:])
            break

        normalized = [
            _strip_arxiv_mathchoice_branch_layout(content)
            for content in groups
        ]
        first = normalized[0]
        if (
            first
            and all(item == first for item in normalized[1:])
            and len(first) <= 32
            and not any(
                marker in first
                for marker in (
                    r'\hbox',
                    r'\vbox',
                    r'\mathchoice',
                    r'\begin',
                    r'\end',
                )
            )
        ):
            parts.append(first)
        else:
            parts.append(tex[start:cursor])
        index = cursor

    return ''.join(parts)


def _replace_arxiv_low_level_picture_boxes(tex: str) -> str:
    if not any(marker in tex for marker in LATEX_LOW_LEVEL_PICTURE_MARKERS):
        return tex

    parts = []
    index = 0
    command_re = re.compile(r'\\(?:hbox|vbox)(?![A-Za-z])')
    while index < len(tex):
        match = command_re.search(tex, index)
        if not match:
            parts.append(tex[index:])
            break

        parts.append(tex[index:match.start()])
        open_brace = tex.find('{', match.end())
        if open_brace < 0:
            parts.append(tex[match.start():])
            break

        content, group_end = _read_arxiv_latex_group(tex, open_brace)
        if content is None:
            parts.append(tex[match.start():])
            break

        full_box = tex[match.start():group_end]
        if any(
            marker in full_box
            for marker in LATEX_LOW_LEVEL_PICTURE_MARKERS
        ):
            parts.append(r'\mathrm{diagram}')
        else:
            parts.append(full_box)
        index = group_end

    return ''.join(parts)


def _simplify_arxiv_fraction_slash_layout(tex: str) -> str:
    return re.sub(r'\\left/\{\}\\right\.', '/', tex)


def _read_arxiv_math_argument_token(
    tex: str,
    start: int,
) -> tuple[Optional[str], int]:
    if start >= len(tex):
        return None, start

    if tex[start] == '{':
        return _read_arxiv_latex_group(tex, start)

    if tex[start] == '\\':
        command_match = re.match(r'\\[A-Za-z]+', tex[start:])
        if command_match is None:
            return tex[start:start + 2], min(len(tex), start + 2)

        token_end = start + command_match.end()
        while token_end < len(tex) and tex[token_end].isspace():
            token_end += 1

        if token_end < len(tex) and tex[token_end] == '{':
            _, group_end = _read_arxiv_latex_group(tex, token_end)
            if group_end != token_end:
                return tex[start:group_end], group_end
        return tex[start:token_end], token_end

    token_match = re.match(r'[A-Za-z0-9.]+', tex[start:])
    if token_match is not None:
        token_end = start + token_match.end()
        return tex[start:token_end], token_end
    return None, start


def _normalize_arxiv_malformed_fraction_denominators(tex: str) -> str:
    parts = []
    index = 0

    while index < len(tex):
        start = tex.find(r'\frac', index)
        if start < 0:
            parts.append(tex[index:])
            break

        parts.append(tex[index:start])
        cursor = start + len(r'\frac')
        numerator, cursor = _read_arxiv_latex_group(tex, cursor)
        if numerator is None:
            parts.append(tex[start:])
            break

        denom_start = cursor
        while denom_start < len(tex) and tex[denom_start].isspace():
            denom_start += 1
        if denom_start >= len(tex):
            parts.append(tex[start:cursor])
            break
        if tex[denom_start] == '{':
            parts.append(tex[start:denom_start])
            index = denom_start
            continue

        denominator, denom_end = _read_arxiv_math_argument_token(
            tex,
            denom_start,
        )
        if denominator is None:
            parts.append(tex[start:cursor])
            index = cursor
            continue

        parts.append(rf'\frac{{{numerator}}}{{{denominator}}}')
        index = denom_end

    return ''.join(parts)


def _simplify_arxiv_tex_primitive_layout(tex: str) -> str:
    if r'\hbox' not in tex and r'\vbox' not in tex:
        return tex

    fragments = []
    for match in re.finditer(r'\$([^$]+)\$', tex):
        fragment = match.group(1)
        fragment = fragment.replace(r'\displaystyle', '').strip()
        if fragment and fragment != '~':
            fragments.append(fragment)

    if not fragments:
        return tex
    if len(fragments) == 1:
        return fragments[0]

    premises = r' \quad '.join(fragments[:-1])
    conclusion = fragments[-1]
    return (
        r'\frac{\begin{array}{c}'
        f'{premises}'
        r'\end{array}}{'
        f'{conclusion}'
        r'}'
    )


def _math_placeholder(index: int) -> str:
    return f'ARXIVMATHPLACEHOLDER{index:06d}'


def _should_preserve_arxiv_inline_math(tex: str) -> bool:
    if not tex:
        return False

    if re.search(
        r'\)\s*_\{[^{}]*,[^{}]*(?:\\leq|\\geq|\\lt|\\gt|=|<|>)'
        r'[^{}]*\}',
        tex,
    ):
        return True

    if re.search(
        r'(?:^|\\(?:in|notin)\s+)'
        r'(?:L|H|W|B|F|C)'
        r'(?:_\{[^{}]+\})?'
        r'(?:\^\{[^{}]+\})?'
        r'(?:_\{[^{}]+\})?'
        r'\s*\(',
        tex,
    ):
        return True

    if (
        r'\in' in tex
        and any(marker in tex for marker in (r'\frac', r'\sqrt'))
        and re.search(r'\\(?:in|notin)\s*[\[(]', tex)
    ):
        return True

    return False


def _format_arxiv_inline_math(tex: str, *, prefer_math: bool = False) -> str:
    tex = _flatten_arxiv_math_environments(tex)
    tex = re.sub(r'\s+', ' ', tex).strip()
    if prefer_math or _should_preserve_arxiv_inline_math(tex):
        return _format_arxiv_inline_math_delimited(tex)
    if not prefer_math:
        plain = _plain_text_arxiv_math(tex)
        if plain is not None:
            return plain
    return _format_arxiv_inline_math_delimited(tex)


def _format_arxiv_inline_math_delimited(tex: str) -> str:
    if not tex:
        return ''
    if re.match(r'^(?:[0-9]|\\\$|[+\-.](?=\d))', tex):
        tex = '{}' + tex
    escaped = []
    for index, char in enumerate(tex):
        if char == '$' and not _is_escaped_markdown_char(tex, index):
            escaped.append(r'\$')
            continue
        escaped.append(char)
    tex = ''.join(escaped)
    return f'${tex}$'


def _replace_arxiv_tex_commands(
    value: str,
    replacements: dict[str, str],
) -> str:
    result = value
    for command in sorted(replacements, key=len, reverse=True):
        pattern = re.escape(command)
        if re.fullmatch(r'\\[A-Za-z]+', command):
            pattern += r'(?![A-Za-z])'
        result = re.sub(pattern, lambda _: replacements[command], result)
    return result


def _plain_text_arxiv_math(tex: str) -> Optional[str]:
    value = tex.replace(r'\displaystyle', '').strip()
    if not value:
        return ''

    simple_symbols = {
        r'\square': '□',
        r'{\square}': '□',
        r'\blacksquare': '■',
        r'{\blacksquare}': '■',
        r'\uparrow': '↑',
        r'\downarrow': '↓',
        r'\infty': '∞',
    }
    if value in simple_symbols:
        return simple_symbols[value]
    if value in {'+', '-', '0', '1'}:
        return value
    if re.fullmatch(r'[-+]?\d+(?:\.\d+)?', value):
        return value

    match = re.fullmatch(
        r'\{?([-+]?\d+(?:\.\d+)?)\}?_\{\\pm\s+([-+]?\d+(?:\.\d+)?)\}',
        value,
    )
    if match:
        return f'{match.group(1)} ± {match.group(2)}'

    match = re.fullmatch(
        r'([-+]?\d+(?:\.\d+)?)\\times\{?10\}?\^\{([-+]?\d+)\}',
        value,
    )
    if match:
        return f'{match.group(1)}×10^{match.group(2)}'

    match = re.fullmatch(r'\{\}\^\{\\(?:text|mathrm)\{([^{}]+)\}\}', value)
    if match:
        return _unicode_arxiv_script(match.group(1), subscript=False)

    plain = _plain_text_author_superscript_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_text_subscript_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_textual_note_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_empty_base_superscript_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_prescripted_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_collection_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_light_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_matrix_heavy_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_overline_product_arxiv_math(value)
    if plain is not None:
        return plain

    plain = _plain_text_symbolic_inline_arxiv_math(value)
    if plain is not None:
        return plain

    blocked_simple_markers = (
        r'\begin',
        r'\binom',
        r'\int',
        r'\lim',
        r'\prod',
        r'\substack',
        r'\sum',
    )
    if not _has_any_arxiv_latex_command(value, blocked_simple_markers):
        plain = _plain_text_simple_arxiv_math(value, max_length=80)
        if plain is not None:
            return plain

    large_operator_markers = (
        r'\int',
        r'\lim',
        r'\prod',
        r'\sum',
    )
    structured_markers = (
        r'\begin',
        r'\binom',
        r'\substack',
    )
    if (
        _has_any_arxiv_latex_command(value, large_operator_markers)
        and not _has_any_arxiv_latex_command(value, structured_markers)
    ):
        plain = _plain_text_simple_arxiv_math(
            value,
            allow_large_operators=True,
            max_length=220,
        )
        if plain is not None:
            return plain

    complex_markers = (
        r'\begin',
        r'\binom',
        r'\frac',
        r'\sqrt',
        r'\sum',
        r'\prod',
        r'\int',
        r'\lim',
        r'\mathcal',
        r'\mathbb',
        r'\mathtt',
        r'\mathbf',
        r'\mathrm',
        r'\overline',
        r'\widehat',
        r'\widetilde',
    )
    if (
        len(value) > 32
        or _has_any_arxiv_latex_command(value, complex_markers)
        or value.count('_') + value.count('^') > 2
        or value.count('{') + value.count('}') > 4
    ):
        return None

    return _plain_text_simple_arxiv_math(value)


def _plain_text_symbolic_inline_arxiv_math(tex: str) -> Optional[str]:
    simple_markers = (
        r'\bar',
        r'\hat',
        r'\mathbf',
        r'\mathbb',
        r'\mathcal',
        r'\mathtt',
        r'\mathrm',
        r'\mathsf',
        r'\overline',
        r'\textbf',
        r'\tilde',
        r'\widehat',
        r'\widetilde',
    )
    if not _has_any_arxiv_latex_command(tex, simple_markers):
        return None

    blocked_markers = (
        r'\begin',
        r'\binom',
        r'\frac',
        r'\int',
        r'\left',
        r'\lim',
        r'\prod',
        r'\right',
        r'\sqrt',
        r'\substack',
        r'\sum',
    )
    if _has_any_arxiv_latex_command(tex, blocked_markers):
        return None

    plain = _plain_text_simple_arxiv_math(tex, max_length=180)
    if plain is None:
        return None
    if not re.search(r'[A-Za-z0-9ℂℕℚℝℤ𝔸𝔼𝔽ℙ𝕊𝕋]', plain):
        return None
    return plain


def _has_arxiv_latex_command(tex: str, command: str) -> bool:
    return re.search(rf'{re.escape(command)}(?![A-Za-z])', tex) is not None


def _has_any_arxiv_latex_command(tex: str, commands: Sequence[str]) -> bool:
    return any(_has_arxiv_latex_command(tex, command) for command in commands)


def _plain_text_textual_note_arxiv_math(tex: str) -> Optional[str]:
    match = re.fullmatch(r'\{\}[_^]\{([\s\S]+)\}', tex)
    if not match:
        return None

    body = match.group(1).strip()
    wrappers = []
    while True:
        text_match = re.fullmatch(
            r'\\(?:mathrm|text|textnormal)\{([\s\S]+)\}',
            body,
        )
        if text_match:
            break

        if len(body) < 2:
            return None

        if body[0] == '(' and body[-1] == ')':
            wrappers.append(('(', ')'))
            body = body[1:-1].strip()
            continue

        if body[0] == '[' and body[-1] == ']':
            wrappers.append(('[', ']'))
            body = body[1:-1].strip()
            continue

        return None

    label = text_match.group(1).strip()
    while label.startswith('{') and label.endswith('}'):
        candidate = label[1:-1].strip()
        if candidate.count('{') != candidate.count('}'):
            break
        label = candidate

    plain = _plain_text_simple_arxiv_math(label, max_length=80)
    if plain is None or not re.search(r'[A-Za-z0-9]', plain):
        return None

    plain = plain.replace('′', "'")
    for left, right in reversed(wrappers):
        plain = f'{left}{plain}{right}'
    return f' {plain}'


def _plain_text_text_subscript_arxiv_math(tex: str) -> Optional[str]:
    stripped = _strip_wrapping_arxiv_math_braces(tex)
    match = re.fullmatch(
        r'(\\[A-Za-z]+|[A-Za-z])'
        r'_\{\\(?:mathrm|text|textnormal)\{([^{}]+)\}\}',
        stripped,
    )
    if not match:
        return None

    base = _plain_text_simple_arxiv_math(match.group(1), max_length=20)
    label = _plain_text_simple_arxiv_math(
        match.group(2),
        allow_large_operators=True,
        max_length=80,
    )
    if base is None or label is None:
        return None
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*', label):
        return None
    return f'{base}_{label}'


def _plain_text_author_superscript_arxiv_math(tex: str) -> Optional[str]:
    stripped = _strip_wrapping_arxiv_math_braces(tex)
    match = re.fullmatch(r'\{\}\^\{([0-9]+)\^\{([^{}]+)\}\}', stripped)
    if not match:
        return None

    primary = _unicode_arxiv_script(match.group(1), subscript=False)
    secondary_raw = match.group(2).strip()
    secondary_raw = secondary_raw.replace(r'\ast', '*')
    secondary_raw = secondary_raw.replace(' ', '')
    if secondary_raw == '*':
        secondary = '∗'
    else:
        secondary = _unicode_arxiv_script(secondary_raw, subscript=False)
        if secondary.startswith('^'):
            secondary = secondary[1:]

    if not primary or not secondary:
        return None
    return f'{primary}{secondary}'


def _plain_text_empty_base_superscript_arxiv_math(
    tex: str,
) -> Optional[str]:
    stripped = _strip_wrapping_arxiv_math_braces(tex)
    if not stripped.startswith('{}^{'):
        return None

    body, index = _extract_arxiv_math_braced_content(stripped, 3)
    if body is None or index != len(stripped):
        return None

    body = body.strip()
    symbol_map = {
        r'\ast': '∗',
        r'\circ': '°',
        r'\dagger': '†',
        r'\ddagger': '‡',
        r'\star': '⋆',
    }
    if body in symbol_map:
        return symbol_map[body]

    plain = _plain_text_simple_arxiv_math(body, max_length=20)
    if plain is None:
        return None
    if plain == '∘':
        return '°'

    script = _unicode_arxiv_script(plain, subscript=False)
    if script.startswith('^'):
        script = script[1:]
    if script:
        return script

    if plain in {'*', '†', '‡'}:
        return plain
    return None


def _plain_text_prescripted_arxiv_math(tex: str) -> Optional[str]:
    if tex.startswith('{'):
        head, index = _extract_arxiv_math_braced_content(tex, 0)
        if head is not None and index < len(tex):
            head_plain = _plain_text_prescripted_arxiv_math(head)
            suffix_plain = _plain_text_simple_arxiv_math(
                tex[index:].strip(),
                max_length=120,
            )
            if head_plain is not None and suffix_plain is not None:
                return f'{head_plain}{suffix_plain}'

    stripped = _strip_wrapping_arxiv_math_braces(tex)
    if not stripped.startswith('{}^{'):
        return None

    prefix, index = _extract_arxiv_math_braced_content(stripped, 3)
    if prefix is None:
        return None

    body_tex = stripped[index:].strip()
    if not body_tex:
        return None

    if body_tex.startswith('{'):
        body, body_end = _extract_arxiv_math_braced_content(body_tex, 0)
        if body is None or body_end != len(body_tex):
            return None
        body_tex = body

    prefix_plain = _plain_text_simple_arxiv_math(prefix, max_length=20)
    body_plain = _plain_text_simple_arxiv_math(body_tex, max_length=120)
    if prefix_plain is None or body_plain is None:
        return None
    return f'{prefix_plain}{body_plain}'


def _plain_text_collection_arxiv_math(tex: str) -> Optional[str]:
    if len(tex) > 160:
        return None

    standalone = re.fullmatch(
        r'\\mathbb\{[FGH]\}(?:\^\{B\})?',
        tex,
    ) or re.fullmatch(
        r'\\mathcal\{[FGH]\}(?:\^\{B\})?_\{\\infty\}',
        tex,
    )
    filtration_definition = (
        tex.startswith(r'\mathbb{')
        and r'\coloneqq(' in tex
        and r')_{t\geq 0}' in tex
    )
    filtration_process = tex.startswith(r'\mathcal{') and (
        r'\coloneqq\sigma(' in tex
        or r'\coloneqq\vee_{t\geq 0}' in tex
        or r'=\vee_{t\geq 0}' in tex
        or tex == r'\mathcal{F}_{t}=\mathcal{F}^{B}_{t}\vee\mathcal{H}_{t}'
    )
    if not (standalone or filtration_definition or filtration_process):
        return None

    blocked_markers = (
        r'\begin',
        r'\binom',
        r'\frac',
        r'\sqrt',
        r'\sum',
        r'\prod',
        r'\int',
        r'\lim',
        r'\partial',
        r'\hat',
        r'\widehat',
        r'\tilde',
        r'\widetilde',
        r'\bar',
        r'\overline',
        r'\mathbb{1}',
    )
    if any(marker in tex for marker in blocked_markers):
        return None

    plain = _plain_text_simple_arxiv_math(
        tex,
        allow_large_operators=True,
        max_length=160,
    )
    if plain is None:
        return None

    plain = plain.replace(':=', ' := ')
    plain = re.sub(r'(?<!\s)=(?!\s)', ' = ', plain)
    plain = re.sub(r'∨(?=[A-Za-z0-9A-Zα-ωΑ-Ω])', '∨ ', plain)
    plain = re.sub(
        r'(?<=[A-Za-z0-9_∞₀₁₂₃₄₅₆₇₈₉ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ])'
        r'∨'
        r'(?=[A-Za-z0-9A-Zα-ωΑ-Ω])',
        ' ∨ ',
        plain,
    )
    plain = re.sub(r'\s+', ' ', plain).strip()
    return plain


def _strip_wrapping_arxiv_math_braces(tex: str) -> str:
    tex = tex.strip()
    while tex.startswith('{') and tex.endswith('}'):
        depth = 0
        wraps_entire_text = True
        for index, char in enumerate(tex):
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
                if depth == 0 and index != len(tex) - 1:
                    wraps_entire_text = False
                    break
        if depth != 0 or not wraps_entire_text:
            break
        tex = tex[1:-1].strip()
    return tex


def _extract_arxiv_math_braced_content(
    tex: str,
    start: int,
) -> tuple[Optional[str], int]:
    if start >= len(tex) or tex[start] != '{':
        return None, start

    depth = 0
    for index in range(start, len(tex)):
        char = tex[index]
        if char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
            if depth == 0:
                return tex[start + 1:index], index + 1
    return None, start


def _plain_text_overline_product_arxiv_math(tex: str) -> Optional[str]:
    atom_pattern = (
        r'\\overline\{(\\[A-Za-z]+|[A-Za-z])\}'
        r'(?:_\{([^{}]+)\}|_([A-Za-z0-9]))?'
    )
    match = re.fullmatch(atom_pattern, tex)
    if match:
        return _format_arxiv_overline_atom(
            match.group(1),
            match.group(2) or match.group(3),
        )

    match = re.fullmatch(
        atom_pattern
        + r'\s*=\s*\\prod_\{([^{}]+)\}\^\{([^{}]+)\}'
        + r'(\\[A-Za-z]+|[A-Za-z])_\{([^{}]+)\}',
        tex,
    )
    if not match:
        return None

    left = _format_arxiv_overline_atom(
        match.group(1),
        match.group(2) or match.group(3),
    )
    product_sub = _plain_text_simple_arxiv_math(match.group(4), max_length=20)
    product_sup = _plain_text_simple_arxiv_math(match.group(5), max_length=20)
    factor = _plain_text_simple_arxiv_math(match.group(6), max_length=20)
    factor_sub = _plain_text_simple_arxiv_math(match.group(7), max_length=20)
    if None in {left, product_sub, product_sup, factor, factor_sub}:
        return None

    return (
        f'{left}=∏'
        f'{_unicode_arxiv_script(product_sub, subscript=True)}'
        f'{_unicode_arxiv_script(product_sup, subscript=False)}'
        f' {factor}{_unicode_arxiv_script(factor_sub, subscript=True)}'
    )


def _format_arxiv_overline_atom(
    base_tex: str,
    subscript_tex: Optional[str],
) -> Optional[str]:
    base = _plain_text_simple_arxiv_math(base_tex, max_length=20)
    if base is None or len(base) != 1:
        return None

    result = f'{base}\u0305'
    if subscript_tex:
        subscript = _plain_text_simple_arxiv_math(subscript_tex, max_length=20)
        if subscript is None:
            return None
        result += _unicode_arxiv_script(subscript, subscript=True)
    return result


def _plain_text_light_arxiv_math(tex: str) -> Optional[str]:
    if len(tex) > 180:
        return None

    light_markers = (
        r'\bf',
        r'\bm',
        r'\mathbf',
        r'\mathrm',
        r'\lbrace',
        r'\rbrace',
        r'\textbf',
        r'\dot',
    )
    if not any(marker in tex for marker in light_markers):
        return None

    blocked_markers = (
        r'\begin',
        r'\binom',
        r'\frac',
        r'\sqrt',
        r'\sum',
        r'\prod',
        r'\int',
        r'\lim',
        r'\left',
        r'\mathcal',
        r'\mathbb',
        r'\partial',
        r'\right',
        r'\bar',
        r'\hat',
        r'\overline',
        r'\tilde',
        r'\widehat',
        r'\widetilde',
    )
    if any(marker in tex for marker in blocked_markers):
        return None

    wrapped = re.fullmatch(r'\\lbrace\s*([\s\S]+?)\s*\\rbrace', tex)
    body = wrapped.group(1) if wrapped else tex
    plain = _plain_text_simple_arxiv_math(body, max_length=180)
    if plain is None:
        return None
    if wrapped:
        return f'{{{plain}}}'
    return plain


def _plain_text_matrix_heavy_arxiv_math(tex: str) -> Optional[str]:
    if not re.search(
        r'\\begin\{(?:array|matrix|pmatrix|bmatrix)\}',
        tex,
    ):
        return None

    plain = _plain_text_simple_arxiv_math(
        tex,
        allow_large_operators=True,
        max_length=280,
    )
    return plain


def _replace_simple_arxiv_inline_matrices(tex: str) -> str:
    if r'\begin{' not in tex:
        return tex

    pattern = re.compile(
        r'(?:\\left(?P<open>[\(\[\{]))?\s*'
        r'\\begin\{(?P<env>array|matrix|pmatrix|bmatrix)\}'
        r'(?:\{[^{}]*\})?'
        r'(?P<body>[\s\S]*?)'
        r'\\end\{(?P=env)\}'
        r'\s*(?:\\right(?P<close>[\)\]\}]))?'
    )

    def render_cell(cell: str) -> str:
        cell = _strip_wrapping_arxiv_math_braces(cell).strip()
        if not cell:
            return '·'

        plain = _plain_text_simple_arxiv_math(
            cell,
            allow_large_operators=True,
            max_length=80,
        )
        if plain is None:
            plain = _plain_text_loose_arxiv_math(cell)
        if plain is None:
            plain = (
                cell.replace(r'\enspace', ' ')
                .replace(r'\quad', ' ')
                .replace(r'\qquad', ' ')
            )
            plain = re.sub(
                r'\\(?:text|textrm|textbf|textsf|mathrm|mathcal|mathbb)'
                r'\{([^{}]+)\}',
                r'\1',
                plain,
            )
            plain = _replace_arxiv_tex_commands(
                plain,
                {
                    r'\in': '∈',
                    r'\lbrace': '{',
                    r'\rbrace': '}',
                    r'\lt': '<',
                    r'\gt': '>',
                },
            )
            plain = plain.replace('\\', '')
            plain = plain.replace('{', '').replace('}', '')
            plain = re.sub(r'\s+', ' ', plain).strip()

        return plain or '·'

    def replace(match: re.Match[str]) -> str:
        body = match.group('body')
        rows = [
            [cell.strip() for cell in row.split('&')]
            for row in re.split(r'(?<!\\)\\\\', body)
            if row.strip()
        ]
        if not rows:
            return match.group(0)

        max_col = max(
            (
                max(
                    (
                        index
                        for index, cell in enumerate(row)
                        if cell.strip()
                    ),
                    default=-1,
                )
                for row in rows
            ),
            default=-1,
        )
        if max_col < 0:
            return match.group(0)

        normalized_rows = [
            [render_cell(cell) for cell in row[:max_col + 1]]
            for row in rows
        ]
        matrix = '; '.join(', '.join(row) for row in normalized_rows)

        left = match.group('open')
        right = match.group('close')
        if left is None or right is None:
            env = match.group('env')
            if env == 'bmatrix':
                left, right = '[', ']'
            else:
                left, right = '(', ')'

        return f'{left}{matrix}{right}'

    previous = None
    while previous != tex:
        previous = tex
        tex = pattern.sub(replace, tex)
    return tex


def _plain_text_simple_arxiv_math(
    tex: str,
    *,
    allow_large_operators: bool = False,
    max_length: int = 220,
) -> Optional[str]:
    def format_fraction(numerator: str, denominator: str) -> str:
        simple = r'[-+]?\d+(?:\.\d+)?'
        if (
            re.fullmatch(simple, numerator.strip())
            and re.fullmatch(simple, denominator.strip())
        ):
            return f'{numerator.strip()}/{denominator.strip()}'
        return f'({numerator})/({denominator})'

    special = _plain_text_overline_product_arxiv_math(tex)
    if special is not None:
        return special

    tex = _replace_simple_arxiv_accent_commands(tex)
    tex = _replace_simple_arxiv_blackboard_commands(tex)
    tex = _replace_simple_arxiv_inline_matrices(tex)
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\boldsymbol',
        lambda content: content,
    )
    tex = tex.replace(r'\biggl', '')
    tex = tex.replace(r'\biggr', '')
    tex = tex.replace(r'\Biggl', '')
    tex = tex.replace(r'\Biggr', '')
    tex = tex.replace(r'\enspace', ' ')

    blocked_commands = {
        r'\begin',
        r'\binom',
        r'\substack',
    }
    if not allow_large_operators:
        blocked_commands.update({
            r'\int',
            r'\lim',
            r'\prod',
            r'\substack',
            r'\sum',
        })
    if any(command in tex for command in blocked_commands):
        return None

    tex = re.sub(r'\\operatorname\*?\{([^{}]+)\}', r'\1', tex)
    tex = tex.replace(r'\lbrace', '⟪')
    tex = tex.replace(r'\rbrace', '⟫')
    tex = re.sub(
        r'\\(?:mathtt|textrm|text|textbf|textsf)\{\{([^{}]+)\}\}',
        r'\1',
        tex,
    )
    tex = re.sub(
        r'\\(?:mathtt|textrm|text|textbf|textsf)\{([^{}]+)\}',
        r'\1',
        tex,
    )
    tex = _replace_arxiv_latex_two_command_args(
        tex,
        r'\frac',
        format_fraction,
    )
    tex = _replace_arxiv_latex_command_arg(
        tex,
        r'\sqrt',
        lambda content: f'√({content})',
    )
    tex = tex.replace(r'\not\in', r'\notin')
    tex = re.sub(r'\\pmod\{([^{}]+)\}', r' mod \1', tex)
    tex = re.sub(r'\\overset\{\\infty\}\{=\}', '≍', tex)
    tex = re.sub(
        r'\\underset\{[^{}]+\}\{\\(?:longrightarrow|to)\}',
        '→',
        tex,
    )
    tex = re.sub(
        r'\\overset\{[^{}]+\}\{\\(?:longrightarrow|to)\}',
        '→',
        tex,
    )
    tex = re.sub(
        r'([_^])\{\\(?:mathtt|mathrm|text|textbf|textsf)\{([^{}]+)\}\}',
        r'\1{\2}',
        tex,
    )
    tex = re.sub(
        r'([_^]\{\\(?:mathtt|mathrm|text|textbf|textsf)\{[^{}]+\}\})'
        r'(?=[A-Za-z\\])',
        r'\1 ',
        tex,
    )
    tex = re.sub(r'([_^]\{[^{}]+\})(?=[A-Za-z\\])', r'\1 ', tex)
    tex = tex.replace(r'\sin', r' \sin')
    tex = re.sub(
        r'\\dot\{([^{}]+)\}',
        lambda match: f'{match.group(1)}\u0307',
        tex,
    )

    commands = {
        r'\alpha': 'α',
        r'\approx': '≈',
        r'\ast': '∗',
        r'\beta': 'β',
        r'\chi': 'χ',
        r'\Delta': 'Δ',
        r'\delta': 'δ',
        r'\ddagger': '‡',
        r'\dagger': '†',
        r'\epsilon': 'ε',
        r'\varepsilon': 'ε',
        r'\eta': 'η',
        r'\equiv': '≡',
        r'\gamma': 'γ',
        r'\Gamma': 'Γ',
        r'\kappa': 'κ',
        r'\ell': 'ℓ',
        r'\hat': '',
        r'\bar': '',
        r'\tilde': '',
        r'\widetilde': '',
        r'\underline': '',
        r'\in': '∈',
        r'\infty': '∞',
        r'\lambda': 'λ',
        r'\Lambda': 'Λ',
        r'\Psi': 'Ψ',
        r'\lesssim': '≲',
        r'\gtrsim': '≳',
        r'\leqslant': '≤',
        r'\leq': '≤',
        r'\le': '≤',
        r'\geqslant': '≥',
        r'\lt': '<',
        r'\geq': '≥',
        r'\ge': '≥',
        r'\gt': '>',
        r'\cdot': '·',
        r'\#': '#',
        r'\char35': '#',
        r'\dots': '…',
        r'\ldots': '…',
        r'\neq': '≠',
        r'\ne': '≠',
        r'\notin': '∉',
        r'\preceq': '≼',
        r'\prec': '≺',
        r'\succeq': '≽',
        r'\subset': '⊂',
        r'\subseteq': '⊆',
        r'\subsetneq': '⊊',
        r'\backslash': '∖',
        r'\setminus': '∖',
        r'\sqcup': '⊔',
        r'\cup': '∪',
        r'\cap': '∩',
        r'\top': 'ᵀ',
        r'\sim': '∼',
        r'\mid': '|',
        r'\iff': '⇔',
        r'\implies': '⇒',
        r'\hookrightarrow': '↪',
        r'\ll': '≪',
        r'\gg': '≫',
        r'\leftarrow': '←',
        r'\rightarrow': '→',
        r'\leftrightarrow': '↔',
        r'\forall': '∀',
        r'\longrightarrow': '→',
        r'\coloneqq': ':=',
        r'\colon': ':',
        r'\bigoplus': '⊕',
        r'\oplus': '⊕',
        r'\dotplus': '∔',
        r'\odot': '⊙',
        r'\cdots': '⋯',
        r'\prime': '′',
        r'\sum': 'Σ',
        r'\prod': 'Π',
        r'\substack': '',
        r'\limsup': 'limsup',
        r'\lim': 'lim',
        r'\int': '∫',
        r'\dim': 'dim',
        r'\gcd': 'gcd',
        r'\underbrace': '',
        r'\overbrace': '',
        r'\langle': '⟨',
        r'\rangle': '⟩',
        r'\lceil': '⌈',
        r'\rceil': '⌉',
        r'\lfloor': '⌊',
        r'\rfloor': '⌋',
        r'\lVert': '‖',
        r'\rVert': '‖',
        r'\Vert': '‖',
        r'\lvert': '|',
        r'\rvert': '|',
        r'\|': '‖',
        r'\%': '%',
        r'\left': '',
        r'\right': '',
        r'\bigl': '',
        r'\bigr': '',
        r'\Bigl': '',
        r'\Bigr': '',
        r'\big': '',
        r'\Big': '',
        r'\biggl': '',
        r'\biggr': '',
        r'\Biggl': '',
        r'\Biggr': '',
        r'\mathcal': '',
        r'\mathbb': '',
        r'\mathbbm': '',
        r'\mathtt': '',
        r'\mathbf': '',
        r'\bm': '',
        r'\bf': '',
        r'\rm': '',
        r'\mathrm': '',
        r'\textrm': '',
        r'\mathsf': '',
        r'\textbf': '',
        r'\NN': 'ℕ',
        r'\QQ': 'ℚ',
        r'\RR': 'ℝ',
        r'\SS': '𝕊',
        r'\ZZ': 'ℤ',
        r'\wzmZZ': 'ℤₘ₀',
        r'\maxid': 'maxid',
        r'\rint': 'rint',
        r'\princfilter': 'princfilter',
        r'\Pr': 'Pr',
        r'\max': 'max',
        r'\sup': 'sup',
        r'\sin': 'sin',
        r'\simeq': '≃',
        r'\cos': 'cos',
        r'\exp': 'exp',
        r'\ln': 'ln',
        r'\log': 'log',
        r'\propto': '∝',
        r'\cal': '',
        r'\mu': 'μ',
        r'\nu': 'ν',
        r'\nabla': '∇',
        r'\omega': 'ω',
        r'\Omega': 'Ω',
        r'\phi': 'ϕ',
        r'\varphi': 'φ',
        r'\Phi': 'Φ',
        r'\pi': 'π',
        r'\Pi': 'Π',
        r'\pm': '±',
        r'\partial': '∂',
        r'\psi': 'ψ',
        r'\rho': 'ρ',
        r'\sigma': 'σ',
        r'\Sigma': 'Σ',
        r'\tau': 'τ',
        r'\Theta': 'Θ',
        r'\theta': 'θ',
        r'\times': '×',
        r'\to': '→',
        r'\vee': '∨',
        r'\wedge': '∧',
        r'\xi': 'ξ',
        r'\zeta': 'ζ',
        r'\varnothing': '∅',
        r'\emptyset': '∅',
        r'\lbrace': '{',
        r'\rbrace': '}',
    }
    result = _replace_arxiv_tex_commands(tex, commands)
    result = result.replace(_ARXIV_COMMAND_BOUNDARY, '')
    result = result.replace('~', ' ')
    for spacing in (r'\,', r'\;', r'\:', r'\!', r'\quad', r'\qquad'):
        result = result.replace(spacing, ' ')

    unknown_commands = re.findall(r'\\[A-Za-z]+', result)
    if unknown_commands:
        return None

    result = result.replace(r'\_', '_')
    result = re.sub(
        r'_\{([^{}]+)\}',
        lambda match: _unicode_arxiv_script(match.group(1), subscript=True),
        result,
    )
    result = result.replace('^{′}', '′')
    result = re.sub(
        r'\^\{([^{}]+)\}',
        lambda match: _unicode_arxiv_script(match.group(1), subscript=False),
        result,
    )
    result = result.replace('^∗', '∗')
    result = re.sub(
        r'_([A-Za-z0-9+\-=()αβγδλμνρσθ])',
        lambda match: _unicode_arxiv_script(match.group(1), subscript=True),
        result,
    )
    result = re.sub(
        r'\^([A-Za-z0-9+\-=()αβγδλμνρσθ])',
        lambda match: _unicode_arxiv_script(match.group(1), subscript=False),
        result,
    )
    result = result.replace('{', '').replace('}', '')
    result = result.replace('⟪', '{')
    result = result.replace('⟫', '}')
    result = re.sub(r'\s+', ' ', result).strip()
    result = re.sub(r'([A-Za-z0-9α-ωΑ-Ωϕφθ∞̅\]₀-₉]+)\s+\(', r'\1(', result)
    result = re.sub(r'\(\s+', '(', result)
    result = re.sub(r'\s+\)', ')', result)
    result = result.replace('{ ', '{').replace(' }', '}')
    script_chars = (
        '₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ'
        'ᵦᵧᵨᵩ⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉʰⁱʲᵏˡᵐⁿ'
        'ᵒᵖʳˢᵗᵀᵘᵛˣᵝᵞᵟᶿ'
    )
    result = re.sub(rf'\}}\s+([{script_chars}])', r'}\1', result)
    result = re.sub(r'\s*([<>=≤≥≠≡≪≫∉])\s*', r'\1', result)
    result = re.sub(
        rf'∂([{script_chars}]+)\s+(?=[A-Za-zα-ωΑ-Ωϕφθ])',
        r'∂\1',
        result,
    )
    result = result.replace('⟨ ', '⟨').replace(' ⟩', '⟩')
    if not result:
        return ''
    if len(result) > max_length:
        return None
    if re.search(r'[`$\\]', result):
        return None
    return result


def _replace_simple_arxiv_blackboard_commands(tex: str) -> str:
    blackboard = {
        'A': '𝔸',
        'C': 'ℂ',
        'E': '𝔼',
        'F': '𝔽',
        'N': 'ℕ',
        'P': 'ℙ',
        'Q': 'ℚ',
        'R': 'ℝ',
        'T': '𝕋',
        'Z': 'ℤ',
    }
    previous = None
    while previous != tex:
        previous = tex
        tex = re.sub(
            r'\\mathbb\{([A-Za-z])\}',
            lambda match: (
                (
                    _ARXIV_COMMAND_BOUNDARY
                    if re.search(r'\\[A-Za-z]+$', match.string[:match.start()])
                    else ''
                )
                + blackboard.get(match.group(1), match.group(1))
            ),
            tex,
        )
    return tex


def _replace_simple_arxiv_accent_commands(tex: str) -> str:
    accent_map = {
        'ddot': '\u0308',
        'dot': '\u0307',
        'hat': '\u0302',
        'widehat': '\u0302',
        'vec': '\u20d7',
        'bar': '\u0305',
        'overline': '\u0305',
        'tilde': '\u0303',
        'widetilde': '\u0303',
    }
    pattern = re.compile(
        r'\\(ddot|dot|hat|widehat|vec|bar|overline|tilde|widetilde)\{'
        r'\s*([A-Za-z]|\\[A-Za-z]+|'
        r'\\(?:mathbf|mathbb|mathrm|mathcal|mathsf|mathtt|text|textbf|'
        r'textnormal|textsf)'
        r'\{(?:[A-Za-z]|\\[A-Za-z]+)\})\s*'
        r'\}',
    )

    def replace(match: re.Match[str]) -> str:
        base = _plain_text_simple_arxiv_atom(match.group(2))
        if base is None:
            return match.group(0)
        return unicodedata.normalize(
            'NFC',
            f'{base}{accent_map[match.group(1)]}',
        )

    previous = None
    while previous != tex:
        previous = tex
        tex = pattern.sub(replace, tex)
    return tex


def _plain_text_simple_arxiv_atom(tex: str) -> Optional[str]:
    tex = tex.strip()
    blackboard_match = re.fullmatch(r'\\mathbb\{([A-Za-z])\}', tex)
    if blackboard_match:
        return _replace_simple_arxiv_blackboard_commands(tex)

    text_match = re.fullmatch(
        r'\\(?:mathbf|mathbb|mathrm|mathcal|mathsf|mathtt|text|textbf|'
        r'textnormal|textsf)'
        r'\{([A-Za-z]|\\[A-Za-z]+)\}',
        tex,
    )
    if text_match:
        return _plain_text_simple_arxiv_atom(text_match.group(1))

    command_map = {
        r'\alpha': 'α',
        r'\beta': 'β',
        r'\chi': 'χ',
        r'\Delta': 'Δ',
        r'\delta': 'δ',
        r'\ddagger': '‡',
        r'\dagger': '†',
        r'\degree': '°',
        r'\epsilon': 'ε',
        r'\varepsilon': 'ε',
        r'\eta': 'η',
        r'\gamma': 'γ',
        r'\Gamma': 'Γ',
        r'\kappa': 'κ',
        r'\lambda': 'λ',
        r'\Lambda': 'Λ',
        r'\Psi': 'Ψ',
        r'\mu': 'μ',
        r'\nu': 'ν',
        r'\omega': 'ω',
        r'\Omega': 'Ω',
        r'\phi': 'ϕ',
        r'\varphi': 'φ',
        r'\Phi': 'Φ',
        r'\pi': 'π',
        r'\Pi': 'Π',
        r'\partial': '∂',
        r'\psi': 'ψ',
        r'\rho': 'ρ',
        r'\sigma': 'σ',
        r'\Sigma': 'Σ',
        r'\tau': 'τ',
        r'\Theta': 'Θ',
        r'\theta': 'θ',
        r'\SS': '𝕊',
        r'\xi': 'ξ',
        r'\zeta': 'ζ',
    }
    if tex in command_map:
        return command_map[tex]
    if re.fullmatch(r'[A-Za-zα-ωΑ-Ωϕφ]', tex):
        return tex
    return None


def _unicode_arxiv_script(text: str, *, subscript: bool) -> str:
    text = text.strip()
    subscript_chars = {
        '0': '₀',
        '1': '₁',
        '2': '₂',
        '3': '₃',
        '4': '₄',
        '5': '₅',
        '6': '₆',
        '7': '₇',
        '8': '₈',
        '9': '₉',
        '+': '₊',
        '-': '₋',
        '=': '₌',
        '(': '₍',
        ')': '₎',
        'a': 'ₐ',
        'e': 'ₑ',
        'h': 'ₕ',
        'i': 'ᵢ',
        'j': 'ⱼ',
        'k': 'ₖ',
        'l': 'ₗ',
        'm': 'ₘ',
        'n': 'ₙ',
        'o': 'ₒ',
        'p': 'ₚ',
        'r': 'ᵣ',
        's': 'ₛ',
        't': 'ₜ',
        'u': 'ᵤ',
        'v': 'ᵥ',
        'x': 'ₓ',
        'β': 'ᵦ',
        'γ': 'ᵧ',
        'ρ': 'ᵨ',
        'φ': 'ᵩ',
        '/': '/',
        ',': ',',
        '.': '.',
    }
    superscript_chars = {
        '0': '⁰',
        '1': '¹',
        '2': '²',
        '3': '³',
        '4': '⁴',
        '5': '⁵',
        '6': '⁶',
        '7': '⁷',
        '8': '⁸',
        '9': '⁹',
        '+': '⁺',
        '-': '⁻',
        '=': '⁼',
        '(': '⁽',
        ')': '⁾',
        'a': 'ᵃ',
        'b': 'ᵇ',
        'c': 'ᶜ',
        'd': 'ᵈ',
        'e': 'ᵉ',
        'h': 'ʰ',
        'i': 'ⁱ',
        'j': 'ʲ',
        'k': 'ᵏ',
        'l': 'ˡ',
        'm': 'ᵐ',
        'n': 'ⁿ',
        'o': 'ᵒ',
        'p': 'ᵖ',
        'r': 'ʳ',
        's': 'ˢ',
        't': 'ᵗ',
        'T': 'ᵀ',
        'u': 'ᵘ',
        'v': 'ᵛ',
        'x': 'ˣ',
        'β': 'ᵝ',
        'γ': 'ᵞ',
        'δ': 'ᵟ',
        'ε': 'ᵋ',
        'θ': 'ᶿ',
        '/': '⁄',
        ',': ',',
        '.': '.',
    }
    mapping = subscript_chars if subscript else superscript_chars
    converted = ''.join(mapping.get(char, '') for char in text)
    if len(converted) == len(text):
        return converted
    if ',' in text:
        prefix = '_' if subscript else '^'
        return f'{prefix}[{text}]'
    prefix = '_' if subscript else '^'
    return f'{prefix}{text}'


def _flatten_arxiv_math_environments(tex: str) -> str:
    if re.search(
        r'\\begin\{(?:array|cases|bmatrix|pmatrix|matrix|gathered)\}',
        tex,
    ):
        return tex.strip()
    tex = tex.replace(r'\begin{split}', '')
    tex = tex.replace(r'\end{split}', '')
    tex = tex.replace(r'\begin{aligned}', '')
    tex = tex.replace(r'\end{aligned}', '')
    tex = re.sub(r'\\\\', r'\\quad ', tex)
    tex = tex.replace('&', '')
    tex = re.sub(r'\s+', ' ', tex)
    return tex.strip()


def _format_arxiv_display_math(tex: str) -> str:
    tex = tex.strip()
    if _split_arxiv_aligned_display_math(tex) is None:
        tex = _flatten_arxiv_math_environments(tex)
    return _format_arxiv_display_blocks(tex)


def _format_arxiv_display_blocks(tex: str) -> str:
    blocks = _split_arxiv_long_display_math(tex)
    return '\n\n'.join(f'$$\n{block}\n$$' for block in blocks)


def _split_arxiv_long_display_math(tex: str) -> list[str]:
    aligned_rows = _split_arxiv_aligned_display_math(tex)
    if aligned_rows is not None:
        return aligned_rows

    if len(tex) <= 900:
        return [tex]

    splitters = (
        r'\\quad\s+(?=\\?[A-Za-z]+(?:_\{[^{}]+\})?\([^)]*\)\\coloneqq)',
        r'\\quad\s+(?=\\frac\{)',
        r'\\qquad\s+(?=\\frac\{)',
    )
    for pattern in splitters:
        parts = re.split(pattern, tex)
        parts = [part.strip() for part in parts if part.strip()]
        if len(parts) > 1 and max(map(len, parts)) < len(tex):
            return parts

    return [tex]


def _split_arxiv_aligned_display_math(tex: str) -> Optional[list[str]]:
    match = re.fullmatch(
        r'\\begin\{aligned\}\s*([\s\S]*?)\s*\\end\{aligned\}',
        tex.strip(),
    )
    if not match:
        return None

    rows = [
        _plain_arxiv_aligned_display_row(row)
        for row in re.split(r'\\\\\s*', match.group(1))
    ]
    rows = [row for row in rows if row]
    if not rows:
        return [tex.strip()]
    if len(rows) == 1:
        return rows

    blocks: list[str] = []
    chunk: list[str] = []
    chunk_len = 0
    for row in rows:
        row_len = len(row)
        if chunk and (len(chunk) >= 4 or chunk_len + row_len > 1000):
            blocks.append(_format_arxiv_flat_aligned_display_chunk(chunk))
            chunk = []
            chunk_len = 0
        chunk.append(row)
        chunk_len += row_len
    if chunk:
        blocks.append(_format_arxiv_flat_aligned_display_chunk(chunk))
    return blocks


def _normalized_arxiv_aligned_display_row(row: str) -> str:
    row = _normalize_arxiv_aligned_row(row.strip())
    row = re.sub(r'\s+', ' ', row).strip()
    if not row:
        return ''
    relation = (
        r'=|<|>|\\leq|\\geq|\\le|\\ge|\\lt|\\gt|\\neq|\\ne|'
        r'\\approx|\\sim|\\simeq|\\equiv|\\in|\\subset|\\subseteq'
    )
    if re.fullmatch(rf'\{{\}}\s*(?:{relation})?', row):
        return ''
    if re.match(rf'^(?:{relation}|[+\-])', row):
        row = f'{{}} {row}'
    return row


def _format_arxiv_flat_aligned_display_chunk(rows: list[str]) -> str:
    return r'\qquad '.join(rows)


def _plain_arxiv_aligned_display_row(row: str) -> str:
    row = _normalized_arxiv_aligned_display_row(row)
    row = row.replace('&', ' ')
    row = re.sub(r'\s+', ' ', row).strip()
    relation = (
        r'=|<|>|\\leq|\\geq|\\le|\\ge|\\lt|\\gt|\\neq|\\ne|'
        r'\\approx|\\sim|\\simeq|\\equiv|\\in|\\subset|\\subseteq'
    )
    if re.match(rf'^(?:{relation}|[+\-])', row):
        row = f'{{}} {row}'
    return row


def _format_latexml_text(text: str) -> str:
    text = text.replace('\u200b', '')
    text = text.replace('\u2003', '&nbsp;' * 4)
    text = text.replace('\u2002', '&nbsp;' * 2)
    text = text.replace('\xa0', ' ')
    text = text.replace('\n', ' ')
    return re.sub(r'[ \t]+', ' ', text)


def _wrap_latexml_markdown_style(text: str, marker: str) -> str:
    stripped = text.strip()
    if not stripped:
        return ''

    prefix = ' ' if text[:1].isspace() else ''
    suffix = ' ' if text[-1:].isspace() else ''
    return f'{prefix}{marker}{stripped}{marker}{suffix}'


def _latexml_inline_to_markdown(node) -> str:
    if isinstance(node, NavigableString):
        return _format_latexml_text(str(node))

    if node.name == 'math':
        tex = _normalize_arxiv_math_tex(
            _extract_arxiv_math_tex(node),
            display=False,
        )
        return _format_arxiv_inline_math(tex)

    if node.name == 'br':
        return '<br>'

    if node.name == 'a':
        href = node.get('href')
        child_text = ''.join(
            _latexml_inline_to_markdown(child)
            for child in node.children
        )
        label = _clean_latexml_inline_markdown(child_text)
        if href and label:
            return f'[{label}]({href})'
        return child_text

    classes = set(node.get('class') or [])
    child_text = ''.join(
        _latexml_inline_to_markdown(child)
        for child in node.children
    )
    if 'ltx_font_bold' in classes:
        parts = []
        bold_parts = []
        for child in node.children:
            child_classes = set(
                getattr(child, 'get', lambda *_: None)('class') or []
            )
            rendered = _latexml_inline_to_markdown(child)
            if 'ltx_font_medium' in child_classes:
                styled = _wrap_latexml_markdown_style(
                    ''.join(bold_parts),
                    '**',
                )
                if styled and rendered and not rendered.startswith(' '):
                    styled = f'{styled} '
                parts.append(styled)
                bold_parts = []
                parts.append(rendered)
            else:
                bold_parts.append(rendered)
        parts.append(
            _wrap_latexml_markdown_style(''.join(bold_parts), '**')
        )
        return ''.join(parts)
    if 'ltx_font_italic' in classes:
        return _wrap_latexml_markdown_style(child_text, '*')
    return child_text


def _clean_latexml_inline_markdown(text: str) -> str:
    protected_segments: dict[str, str] = {}

    def protect(match: re.Match[str]) -> str:
        key = f'ARXIVINLINEPLACEHOLDER{len(protected_segments):06d}'
        protected_segments[key] = match.group(0)
        return key

    text = re.sub(r'\$[^$\n]*\$', protect, text)
    text = text.replace('&nbsp;', 'ARXIVNBSPPLACEHOLDER')
    text = re.sub(r'(?<!&nbsp;) {2,}', ' ', text)
    text = re.sub(r'\s+([,.;:])', r'\1', text)
    text = text.replace('ARXIVNBSPPLACEHOLDER', '&nbsp;')
    for key, segment in protected_segments.items():
        text = text.replace(key, segment)
    return text.strip()


def _format_latexml_algorithm_line(line_node) -> Optional[str]:
    fragment = BeautifulSoup(str(line_node), 'html.parser')
    normalized = fragment.select_one('.ltx_listingline')
    if normalized is None:
        return None

    tag = normalized.select_one('.ltx_tag_listingline')
    line_no = tag.get_text('', strip=True).rstrip(':') if tag else ''
    if tag is not None:
        tag.decompose()

    text = _format_arxiv_latexml_node_text(normalized)
    if not text:
        return None

    if line_no.isdigit():
        return f'{line_no}. {text}'
    if line_no:
        return f'{line_no}: {text}'
    return text


def _is_complex_arxiv_algorithm_listing(listing) -> bool:
    if listing.select_one(
        '.ltx_inline-block, .ltx_minipage, .ltx_rule, .ltx_equation'
    ) is None:
        return False
    return any(
        line.select_one('.ltx_minipage, .ltx_inline-block')
        is not None
        for line in listing.select('.ltx_listingline')
    )


def _extract_arxiv_listing_line_minipage_width(line_node) -> Optional[float]:
    for child in line_node.find_all('span', recursive=False):
        classes = set(child.get('class') or [])
        if 'ltx_minipage' not in classes:
            continue
        style = child.get('style') or ''
        match = re.search(r'width:([0-9.]+)pt', style)
        if match is None:
            continue
        try:
            return float(match.group(1))
        except ValueError:
            return None
    return None


def _count_arxiv_listing_line_leading_spacers(line_node) -> int:
    children = [
        child
        for child in line_node.children
        if not isinstance(child, NavigableString) or child.strip()
    ]
    count = 0
    for child in children[1:]:
        if not getattr(child, 'name', None):
            break
        classes = set(child.get('class') or [])
        if 'ltx_inline-block' not in classes or 'ltx_minipage' in classes:
            break
        if child.get_text('', strip=True):
            break
        count += 1
    return count


def _estimate_arxiv_listing_indent_level(
    line_node,
    *,
    max_width: Optional[float],
    width_step: float,
) -> int:
    leading_spacers = _count_arxiv_listing_line_leading_spacers(line_node)
    if leading_spacers <= 0:
        return 0

    width = _extract_arxiv_listing_line_minipage_width(line_node)
    if width is None or max_width is None or width_step <= 0:
        return 1

    level = int(round((max_width - width) / width_step))
    return max(1, level)


def _prune_arxiv_algorithm_line_layout_nodes(line_node) -> None:
    for rule in line_node.select('.ltx_rule'):
        rule.decompose()

    for equation in line_node.select('.ltx_equation'):
        if equation.find('math') is None:
            equation.decompose()

    for inline_block in list(line_node.select('span.ltx_inline-block')):
        classes = set(inline_block.get('class') or [])
        if 'ltx_minipage' in classes:
            continue
        if inline_block.get_text('', strip=True):
            continue
        inline_block.decompose()


def _format_arxiv_latexml_code_text(node) -> str:
    if isinstance(node, NavigableString):
        return _format_latexml_text(str(node))

    if not getattr(node, 'name', None):
        return ''

    classes = set(node.get('class') or [])
    if node.name == 'annotation':
        return ''
    if node.name in {'svg', 'g', 'path'}:
        return ''
    if 'ltx_rule' in classes:
        return ''
    if 'ltx_tag_listingline' in classes:
        return ''
    if node.name == 'math' or 'ltx_Math' in classes:
        tex = _extract_arxiv_math_tex(node)
        tex = _normalize_arxiv_math_tex(
            tex,
            display=node.get('display') == 'block',
        )
        return _plain_text_arxiv_code_math(tex)
    if node.name == 'br':
        return ' '

    rendered = ''.join(
        _format_arxiv_latexml_code_text(child)
        for child in node.children
    )
    rendered = rendered.replace('&nbsp;', ' ')
    rendered = rendered.replace('\u200b', '')
    rendered = re.sub(r'[ \t]+', ' ', rendered)
    rendered = re.sub(r'\s+([,.;:])', r'\1', rendered)
    return rendered


def _format_latexml_algorithm_code_line(
    line_node,
    *,
    max_width: Optional[float],
    width_step: float,
) -> Optional[str]:
    indent_level = _estimate_arxiv_listing_indent_level(
        line_node,
        max_width=max_width,
        width_step=width_step,
    )

    fragment = BeautifulSoup(str(line_node), 'html.parser')
    normalized = fragment.select_one('.ltx_listingline')
    if normalized is None:
        return None

    tag = normalized.select_one('.ltx_tag_listingline')
    line_no = tag.get_text('', strip=True).rstrip(':') if tag else ''
    if tag is not None:
        tag.decompose()

    _prune_arxiv_algorithm_line_layout_nodes(normalized)
    text = _format_arxiv_latexml_code_text(normalized)
    text = re.sub(r'\s+', ' ', text).strip()
    if not text:
        return None

    indent = '    ' * indent_level
    if line_no:
        return f'{line_no}: {indent}{text}'
    return f'{indent}{text}' if indent else text


def _format_arxiv_complex_algorithm_listing(listing) -> Optional[str]:
    listing_lines = list(listing.select('.ltx_listingline'))
    if not listing_lines:
        return None

    widths = [
        width
        for line_node in listing_lines
        for width in [_extract_arxiv_listing_line_minipage_width(line_node)]
        if width is not None
    ]
    max_width = max(widths) if widths else None
    unique_widths = sorted({round(width, 1) for width in widths}, reverse=True)
    width_gaps = [
        round(left - right, 1)
        for left, right in zip(unique_widths, unique_widths[1:])
        if left - right > 0.5
    ]
    significant_width_gaps = [
        gap
        for gap in width_gaps
        if gap >= 3.0
    ]
    width_step = min(significant_width_gaps) if significant_width_gaps else 15.0

    lines = [
        formatted
        for line_node in listing_lines
        for formatted in [
            _format_latexml_algorithm_code_line(
                line_node,
                max_width=max_width,
                width_step=width_step,
            )
        ]
        if formatted
    ]
    if not lines:
        return None

    return _format_arxiv_fenced_code('\n'.join(lines), language='text')


def _append_arxiv_algorithm_blocks(node, blocks) -> None:
    if isinstance(node, NavigableString):
        return

    classes = set(node.get('class') or [])
    if 'ltx_listing' in classes:
        if _is_complex_arxiv_algorithm_listing(node):
            code_block = _format_arxiv_complex_algorithm_listing(node)
            if code_block:
                blocks.append(('code', code_block))
            return
        lines = [
            formatted
            for line in node.select('.ltx_listingline')
            for formatted in [_format_latexml_algorithm_line(line)]
            if formatted
        ]
        if lines:
            blocks.append(('steps', '\n'.join(lines)))
        return

    if node.name == 'figcaption':
        return

    if node.name == 'p':
        text = _format_arxiv_latexml_node_text(node).strip()
        if text:
            blocks.append(('text', text))
        return

    child_blocks = [
        child
        for child in node.children
        if not isinstance(child, NavigableString)
        and (
            child.name in {'div', 'p', 'section', 'figure'}
            or 'ltx_listing' in (child.get('class') or [])
        )
    ]
    if child_blocks:
        for child in child_blocks:
            _append_arxiv_algorithm_blocks(child, blocks)
        return

    text = _format_arxiv_latexml_node_text(node).strip()
    if text:
        blocks.append(('text', text))


def _build_arxiv_algorithm_markdown_block(figure) -> Optional[str]:
    caption = figure.find('figcaption', recursive=False)
    if caption is None:
        return None

    raw_caption_text = caption.get_text(' ', strip=True)
    if not raw_caption_text or not re.match(r'(?i)^algorithm\b', raw_caption_text):
        return None
    caption_text = _format_arxiv_latexml_node_text(caption).replace('**', '')
    if not caption_text:
        caption_text = raw_caption_text

    blocks = []
    for child in figure.find_all(recursive=False):
        if child is caption:
            continue
        _append_arxiv_algorithm_blocks(child, blocks)

    if not blocks:
        return None

    block = []
    if caption_text:
        block.append(f'**{caption_text}**')
        block.append('')

    for index, (_, content) in enumerate(blocks):
        if index:
            block.append('')
        block.append(content)

    return '\n'.join(block)


def _replace_arxiv_algorithm_figures(root, register) -> None:
    for figure in root.select('figure'):
        if _build_arxiv_algorithm_markdown_block(figure) is not None:
            continue
        if figure.find('figcaption', recursive=False) is not None:
            continue
        if figure.find(class_='ltx_listing', recursive=False) is not None:
            continue
        if figure.find('img') is not None or figure.find('table') is not None:
            continue

        nested_figures = figure.find_all('figure')
        if not nested_figures:
            continue

        nested_blocks = [
            block
            for nested in nested_figures
            for block in [_build_arxiv_algorithm_markdown_block(nested)]
            if block
        ]
        if not nested_blocks or len(nested_blocks) != len(nested_figures):
            continue

        replacement = '\n\n' + '\n\n'.join(nested_blocks) + '\n\n'
        figure.replace_with(NavigableString(register(replacement)))

    for figure in root.select('figure'):
        block = _build_arxiv_algorithm_markdown_block(figure)
        if block is None:
            continue
        replacement = '\n\n' + block + '\n\n'
        figure.replace_with(NavigableString(register(replacement)))


def _replace_arxiv_latexml_listings(root, register) -> None:
    for figure in root.select('figure.ltx_lstlisting'):
        listing = figure.select_one('.ltx_listing')
        if listing is None:
            continue

        caption = figure.select_one('figcaption')
        caption_text = ''
        if caption is not None:
            caption_text = _format_arxiv_latexml_node_text(caption)

        replacement = _format_arxiv_latexml_listing(
            listing,
            caption_text=caption_text,
        )
        if replacement is None:
            continue
        figure.replace_with(NavigableString(register(replacement)))

    for listing in root.select('div.ltx_listing.ltx_lstlisting'):
        if listing.find_parent('figure') is not None:
            continue

        replacement = _format_arxiv_latexml_listing(listing)
        if replacement is None:
            continue
        listing.replace_with(NavigableString(register(replacement)))


def _format_arxiv_latexml_listing(
    listing,
    *,
    caption_text: str = '',
) -> Optional[str]:
    code = _extract_arxiv_listing_data_text(listing)
    if code is None:
        lines = [
            line
            for line_node in listing.select('.ltx_listingline')
            for line in [_extract_arxiv_listing_line_text(line_node)]
            if line is not None
        ]
        code = '\n'.join(lines)

    code = code.strip('\r\n')
    if not code:
        return None

    language = _detect_arxiv_listing_language(listing, code=code)
    block = []
    if caption_text:
        block.append(f'**{caption_text}**')
        block.append('')
    block.append(_format_arxiv_fenced_code(code, language=language))
    return '\n\n' + '\n'.join(block) + '\n\n'


def _extract_arxiv_listing_data_text(listing) -> Optional[str]:
    link = listing.select_one('.ltx_listing_data a[href^="data:text/plain"]')
    if link is None:
        return None

    href = link.get('href') or ''
    try:
        payload, _mime = _decode_image_data_url(href)
    except Exception:
        return None
    return payload.decode('utf-8', errors='replace')


def _extract_arxiv_listing_line_text(line_node) -> Optional[str]:
    text = line_node.get_text('', strip=False)
    text = text.strip('\r\n').replace('␣', ' ')
    return text if text else None


def _detect_arxiv_listing_language(listing, *, code: str = '') -> str:
    for class_name in listing.get('class') or []:
        match = re.fullmatch(r'ltx_lst_language_(.+)', class_name)
        if match:
            return re.sub(r'[^A-Za-z0-9_+-]', '', match.group(1)).lower()
    return _infer_arxiv_listing_language(code)


def _infer_arxiv_listing_language(code: str) -> str:
    stripped = code.lstrip()
    if not stripped:
        return ''

    if (
        re.search(r'(?m)^\s*"[^"\n]+"\s*:', code)
        and re.search(r'[{}\[\]]', code)
    ):
        return 'json'
    if stripped.startswith(('<?xml', '<svg', '<html', '<!DOCTYPE html')):
        return 'xml'
    if re.search(r'(?m)^\s*(?:def|class)\s+\w+|\bimport\s+\w+', code):
        return 'python'
    return ''


def _format_arxiv_fenced_code(code: str, *, language: str = '') -> str:
    longest_fence = max(
        (len(match.group(0)) for match in re.finditer(r'`+', code)),
        default=0,
    )
    fence = '`' * max(3, longest_fence + 1)
    opening = f'{fence}{language}' if language else fence
    return f'{opening}\n{code}\n{fence}'


def _replace_arxiv_latexml_tables(root, register) -> None:
    for figure in root.select('figure.ltx_table'):
        if figure.select_one('table.ltx_equation, table.ltx_equationgroup'):
            continue

        tabular = figure.select_one('.ltx_tabular')
        if tabular is None:
            continue

        table = _format_arxiv_latexml_table_figure(figure, tabular)
        if table is None:
            continue

        figure.replace_with(NavigableString(register(table)))


def _replace_arxiv_latexml_standalone_tabulars(root, register) -> None:
    processed_containers: set[int] = set()
    for tabular in root.select('.ltx_tabular'):
        if tabular.find_parent(class_='ltx_tabular') is not None:
            continue

        figure = tabular.find_parent('figure')
        if figure is not None and _has_arxiv_latexml_class(figure, 'ltx_table'):
            continue

        equation_table = tabular.find_parent('table')
        if equation_table is not None and (
            _has_arxiv_latexml_class(equation_table, 'ltx_equation')
            or _has_arxiv_latexml_class(equation_table, 'ltx_equationgroup')
        ):
            continue

        container = _find_arxiv_latexml_tabular_container(tabular)
        if container is None or id(container) in processed_containers:
            continue

        block = _format_arxiv_latexml_standalone_tabular_block(
            container,
            tabular,
        )
        if block is None:
            continue

        processed_containers.add(id(container))
        container.replace_with(NavigableString(register(block)))


def _find_arxiv_latexml_tabular_container(tabular):
    for ancestor in tabular.parents:
        if isinstance(ancestor, NavigableString):
            continue
        if ancestor.name == 'figure' and _has_arxiv_latexml_class(
            ancestor,
            'ltx_table',
        ):
            return None
        if ancestor.name == 'table' and (
            _has_arxiv_latexml_class(ancestor, 'ltx_equation')
            or _has_arxiv_latexml_class(ancestor, 'ltx_equationgroup')
        ):
            return None
        if ancestor.name == 'p' and _has_arxiv_latexml_class(ancestor, 'ltx_p'):
            return ancestor
        if ancestor.name == 'div' and _has_arxiv_latexml_class(
            ancestor,
            'ltx_para',
        ):
            return ancestor
    return None


def _format_arxiv_latexml_standalone_tabular_block(
    container,
    tabular,
) -> Optional[str]:
    rows = _extract_arxiv_latexml_table_rows(tabular)
    if len(rows) < 2:
        return None

    markdown = _format_arxiv_markdown_table(rows)
    if not markdown:
        return None

    fragment = BeautifulSoup(str(container), 'html.parser')
    clone = None
    container_id = container.get('id')
    if container_id:
        clone = fragment.find(id=container_id)
    if clone is None:
        clone = fragment.find(container.name)
    if clone is None:
        return None

    for nested in clone.select('.ltx_tabular'):
        nested.decompose()
    caption_text = _format_arxiv_latexml_node_text(clone)
    caption_text = caption_text.replace('<br>', ' ')
    caption_text = caption_text.replace('<br/>', ' ')
    caption_text = caption_text.replace('&nbsp;', ' ')
    caption_text = re.sub(r'\s+', ' ', caption_text).strip()

    parts = []
    if caption_text:
        parts.extend([caption_text, ''])
    parts.append(markdown)
    return '\n\n' + '\n'.join(parts) + '\n\n'


def _format_arxiv_latexml_table_figure(figure, tabular) -> Optional[str]:
    rows = _extract_arxiv_latexml_table_rows(tabular)
    if len(rows) < 2:
        return None

    caption = figure.select_one('figcaption')
    caption_text = ''
    if caption is not None:
        caption_text = _format_arxiv_latexml_node_text(caption)

    markdown = _format_arxiv_markdown_table(rows)
    if not markdown:
        return None

    parts = []
    if caption_text:
        parts.extend([caption_text, ''])
    parts.append(markdown)
    return '\n\n' + '\n'.join(parts) + '\n\n'


def _extract_arxiv_latexml_table_rows(tabular) -> list[list[str]]:
    raw_rows = []
    for section in tabular.find_all(recursive=False):
        if not _has_arxiv_latexml_class(section, 'ltx_thead') and not (
            _has_arxiv_latexml_class(section, 'ltx_tbody')
        ):
            continue
        for row in section.find_all(recursive=False):
            if _has_arxiv_latexml_class(row, 'ltx_tr'):
                raw_rows.append(row)
    if not raw_rows:
        if _has_arxiv_latexml_class(tabular, 'ltx_tr'):
            raw_rows = [tabular]
        else:
            raw_rows = [
                child
                for child in tabular.find_all(recursive=False)
                if _has_arxiv_latexml_class(child, 'ltx_tr')
            ]

    active_rowspans: dict[int, int] = {}
    rows = []
    for row in raw_rows:
        cells = [
            child
            for child in row.find_all(recursive=False)
            if _has_arxiv_latexml_class(child, 'ltx_td')
        ]
        if not cells and not active_rowspans:
            continue

        next_rowspans: dict[int, int] = {}
        output = []
        column = 0

        def consume_active_cell() -> bool:
            nonlocal column
            if column not in active_rowspans:
                return False
            output.append('')
            remaining = active_rowspans[column] - 1
            if remaining > 0:
                next_rowspans[column] = remaining
            column += 1
            return True

        for cell in cells:
            while consume_active_cell():
                pass

            text = _format_arxiv_latexml_node_text(cell)
            colspan = _arxiv_latexml_span_count(cell, 'ltx_colspan')
            rowspan = _arxiv_latexml_span_count(cell, 'ltx_rowspan')
            repeat_colspan_text = colspan > 1 and len(cells) > 1
            for offset in range(colspan):
                output.append(text if offset == 0 or repeat_colspan_text else '')
                if rowspan > 1:
                    next_rowspans[column + offset] = max(
                        next_rowspans.get(column + offset, 0),
                        rowspan - 1,
                    )
            column += colspan

        while any(span_column >= column for span_column in active_rowspans):
            if not consume_active_cell():
                output.append('')
                column += 1

        if any(cell.strip() for cell in output):
            rows.append(output)
        active_rowspans = next_rowspans

    column_count = max((len(row) for row in rows), default=0)
    if column_count <= 1:
        return []
    rows = [
        row + [''] * (column_count - len(row))
        for row in rows
    ]
    return _drop_empty_arxiv_table_columns(rows)


def _drop_empty_arxiv_table_columns(rows: list[list[str]]) -> list[list[str]]:
    if not rows:
        return rows

    width = max((len(row) for row in rows), default=0)
    keep_indexes = [
        index
        for index in range(width)
        if any(
            index < len(row) and row[index].strip()
            for row in rows
        )
    ]
    if not keep_indexes:
        return rows
    return [
        [row[index] for index in keep_indexes]
        for row in rows
    ]


def _format_arxiv_latexml_node_text(node) -> str:
    text = ''.join(_latexml_inline_to_markdown(child) for child in node.children)
    text = _clean_latexml_inline_markdown(text)
    text = text.replace('\n', ' ')
    text = re.sub(r'\s+', ' ', text).strip()
    text = re.sub(r'\s+([,.;:])', r'\1', text)
    return text


def _arxiv_latexml_span_count(node, class_prefix: str) -> int:
    attr_name = (
        'colspan' if class_prefix == 'ltx_colspan' else 'rowspan'
    )
    attr_value = node.get(attr_name)
    if attr_value and str(attr_value).isdigit():
        return max(1, int(attr_value))

    for class_name in node.get('class') or []:
        match = re.fullmatch(rf'{re.escape(class_prefix)}_(\d+)', class_name)
        if match:
            return max(1, int(match.group(1)))
    return 1


def _has_arxiv_latexml_class(node, class_name: str) -> bool:
    return class_name in set(getattr(node, 'get', lambda *_: [])('class') or [])


def _format_arxiv_markdown_table(rows: list[list[str]]) -> str:
    if len(rows) < 2:
        return ''

    header = rows[0]
    body_start = 1
    if _should_merge_arxiv_table_header(rows):
        header = [
            _merge_arxiv_table_header_cell(primary, secondary)
            for primary, secondary in zip(rows[0], rows[1])
        ]
        body_start = 2

    if not any(cell.strip() for cell in header):
        return ''

    lines = [
        _format_arxiv_markdown_table_row(header),
        _make_arxiv_markdown_separator(len(header)),
    ]
    for row in rows[body_start:]:
        if not any(cell.strip() for cell in row):
            continue
        lines.append(_format_arxiv_markdown_table_row(row))
    return '\n'.join(lines)


def _should_merge_arxiv_table_header(rows: list[list[str]]) -> bool:
    if len(rows) < 3:
        return False

    first = rows[0]
    second = rows[1]
    first_nonempty = sum(1 for cell in first if cell.strip())
    second_nonempty = sum(1 for cell in second if cell.strip())
    if first_nonempty < 2 or second_nonempty < 2:
        return False
    if second_nonempty < max(2, len(second) // 3):
        return False
    return any(not cell.strip() for cell in second[:2])


def _merge_arxiv_table_header_cell(primary: str, secondary: str) -> str:
    primary = primary.strip()
    secondary = secondary.strip()
    if not primary:
        return secondary
    if not secondary or primary == secondary:
        return primary
    return f'{primary} {secondary}'


def _format_arxiv_markdown_table_row(cells: list[str]) -> str:
    return '| ' + ' | '.join(
        _escape_arxiv_markdown_table_cell(cell)
        for cell in cells
    ) + ' |'


def _escape_arxiv_markdown_table_cell(cell: str) -> str:
    cell = cell.replace('\n', '<br>')
    cell = re.sub(r'\s+', ' ', cell).strip()
    return cell.replace('|', r'\|')


def _format_arxiv_latexml_equation_table(table) -> Optional[str]:
    rows = []
    tags = []
    for tag_node in table.select('.ltx_tag_equation'):
        tag = tag_node.get_text(' ', strip=True)
        if tag and tag not in tags:
            tags.append(tag)

    for row_node in table.find_all('tr'):
        cells = []
        for cell_node in row_node.find_all(['td', 'th'], recursive=False):
            if cell_node.select_one('.ltx_tag_equation'):
                continue

            cell_text = cell_node.get_text(' ', strip=True)
            if not cell_text or cell_text.startswith('('):
                continue

            tex_parts = [
                _flatten_arxiv_math_environments(
                    _normalize_arxiv_math_tex(
                        _extract_arxiv_math_tex(math_node),
                        display=True,
                    )
                )
                for math_node in cell_node.select('math')
            ]
            tex_parts = [tex for tex in tex_parts if tex]
            if tex_parts:
                cells.append(r'\quad '.join(tex_parts))

        if cells:
            rows.append(cells)

    if not rows:
        return None

    if len(rows) == 1 and len(rows[0]) == 1:
        body = rows[0][0]
    else:
        body = '\n'.join(
            ' & '.join(row) + (r'\\' if index < len(rows) - 1 else '')
            for index, row in enumerate(rows)
        )
        body = f'\\begin{{aligned}}\n{body}\n\\end{{aligned}}'

    tag_text = f'\n\n{" ".join(tags)}' if tags else ''
    return f'\n\n{_format_arxiv_display_blocks(body)}{tag_text}\n\n'


def _replace_arxiv_math_nodes(
    root,
    *,
    register=None,
    include_algorithm_figures: bool = True,
) -> dict[str, str]:
    replacements = {} if register is None else None

    def local_register(replacement: str) -> str:
        assert replacements is not None
        placeholder = _math_placeholder(len(replacements))
        replacements[placeholder] = replacement
        return placeholder

    register_fn = register or local_register

    _replace_arxiv_latexml_listings(root, register_fn)
    if include_algorithm_figures:
        _replace_arxiv_algorithm_figures(root, register_fn)
    _replace_arxiv_latexml_tables(root, register_fn)
    _replace_arxiv_latexml_standalone_tabulars(root, register_fn)

    for table in root.select('table.ltx_equation, table.ltx_equationgroup'):
        replacement = _format_arxiv_latexml_equation_table(table)
        if replacement is None:
            continue
        table.replace_with(NavigableString(register_fn(replacement)))

    for math_node in root.select('math'):
        is_display = math_node.get('display') == 'block'
        is_table_math = math_node.find_parent('table') is not None
        tex = _normalize_arxiv_math_tex(
            _extract_arxiv_math_tex(math_node),
            display=is_display,
        )
        if not tex:
            continue
        if is_display:
            replacement = f'\n\n{_format_arxiv_display_math(tex)}\n\n'
        else:
            replacement = _format_arxiv_inline_math(
                tex,
                prefer_math=is_table_math,
            )
        math_node.replace_with(NavigableString(register_fn(replacement)))

    return replacements or {}


def _decode_image_data_url(src: str) -> tuple[bytes, str]:
    match = DATA_URL_RE.match(src)
    if not match:
        raise ValueError('Invalid image data URL.')

    mime = match.group('mime') or 'application/octet-stream'
    payload = match.group('data') or ''
    if match.group('encoding'):
        return base64.b64decode(payload), mime
    return unquote_to_bytes(payload), mime


def _clean_markdown_text(markdown: str) -> str:
    markdown = LATEX_TABLE_COLOR_MARKDOWN_RE.sub('', markdown)
    markdown = re.sub(r'(?m)^[ \t]*\\justify[ \t]*\n?', '', markdown)
    markdown = _normalize_arxiv_publisher_metadata(markdown)
    markdown = _normalize_arxiv_latex_metadata(markdown)
    markdown = re.sub(r'(?<=\S)\s*\$\\\$\s*(?=\S)', ' & ', markdown)
    markdown = _drop_empty_markdown_images(markdown)
    markdown = _clean_arxiv_fenced_code_math(markdown)
    markdown = _normalize_arxiv_list_markers(markdown)
    lines = [line.rstrip() for line in markdown.splitlines()]
    lines = _convert_arxiv_equation_tables(lines)
    lines = _normalize_blank_header_tables(lines)
    lines = _demote_arxiv_table_inline_math(lines)
    lines = _normalize_arxiv_markdown_table_widths(lines)
    lines = [
        line for line in lines
        if not re.fullmatch(r'[ \t]*\|\s*(?:\|\s*)+', line)
    ]
    markdown = '\n'.join(lines)
    markdown, fenced_code_blocks = _protect_markdown_fenced_code_blocks(
        markdown,
    )
    markdown = _escape_arxiv_currency_dollars(markdown)
    markdown = _rewrite_markdown_display_math(markdown)
    markdown = _rewrite_markdown_inline_math(markdown)
    markdown = re.sub(r'(?<!\n)\$\$(?!\n)', '$ $', markdown)
    markdown = re.sub(
        r'(?<=[A-Za-z0-9\]\)])(?=\([A-Z][a-z][^)\n]{0,80}\))',
        ' ',
        markdown,
    )
    markdown = re.sub(
        r'(?<=[^\s$])\s{2,}(?=\([A-Za-z0-9])',
        ' ',
        markdown,
    )
    superscript_chars = (
        '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾'
        'ᵃᵇᶜᵈᵉʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛˣᵝᵞᵟᶿ∗†‡°'
    )
    markdown = re.sub(
        rf'\n(?=[{superscript_chars},.]+\n)',
        '',
        markdown,
    )
    markdown = re.sub(
        rf'(?m)^([{superscript_chars},.]+)\n(?=[A-Za-z])',
        r'\1 ',
        markdown,
    )
    markdown = re.sub(
        rf'(?m)^([{superscript_chars},.]+)(?=[A-Za-z])',
        r'\1 ',
        markdown,
    )
    markdown = _demote_dense_inline_math(markdown)
    markdown = _demote_dense_display_math(markdown)
    markdown = _restore_markdown_fenced_code_blocks(
        markdown,
        fenced_code_blocks,
    )
    markdown = re.sub(r'\n{4,}', '\n\n\n', markdown)
    return markdown.strip()


def _protect_markdown_fenced_code_blocks(
    markdown: str,
) -> tuple[str, dict[str, str]]:
    protected_blocks = {}

    def protect(match: re.Match[str]) -> str:
        key = f'ARXIVFENCEDCODEPLACEHOLDER{len(protected_blocks):06d}'
        protected_blocks[key] = match.group(0)
        return key

    markdown = re.sub(
        r'(?ms)^`{3,}[^\n]*\n.*?^`{3,}\s*$',
        protect,
        markdown,
    )
    return markdown, protected_blocks


def _restore_markdown_fenced_code_blocks(
    markdown: str,
    protected_blocks: dict[str, str],
) -> str:
    for key, block in protected_blocks.items():
        markdown = markdown.replace(key, block)
    return markdown


def _escape_arxiv_currency_dollars(markdown: str) -> str:
    parts = []
    index = 0

    while index < len(markdown):
        if (
            markdown[index] != '$'
            or _is_escaped_markdown_char(markdown, index)
            or (index + 1 < len(markdown) and markdown[index + 1] == '$')
            or index + 1 >= len(markdown)
            or not markdown[index + 1].isdigit()
        ):
            parts.append(markdown[index])
            index += 1
            continue

        next_dollar = index + 1
        while next_dollar < len(markdown):
            if markdown[next_dollar] == '\n':
                next_dollar = -1
                break
            if (
                markdown[next_dollar] == '$'
                and not _is_escaped_markdown_char(markdown, next_dollar)
            ):
                break
            next_dollar += 1

        if next_dollar == -1 or next_dollar >= len(markdown):
            parts.append(r'\$')
            index += 1
            continue

        body = markdown[index + 1:next_dollar].strip()
        if _looks_like_arxiv_inline_math_body(body):
            parts.append('$')
        else:
            parts.append(r'\$')
        index += 1

    return ''.join(parts)


def _looks_like_arxiv_inline_math_body(body: str) -> bool:
    if not body:
        return False
    if re.search(r'\\[A-Za-z]+|[_^{}=<>]|\\[<>]|[+\-*/]', body):
        return True
    if len(body) <= 24 and re.fullmatch(r'[\d., ]+', body):
        return True
    if ' ' not in body and len(body) <= 16:
        return True
    return False


def _rewrite_markdown_display_math(markdown: str) -> str:
    protected_blocks: dict[str, str] = {}

    def protect(match: re.Match[str]) -> str:
        placeholder = (
            f'ARXIVDISPLAYPROTECTED{len(protected_blocks):06d}'
        )
        protected_blocks[placeholder] = match.group(0)
        return placeholder

    markdown = re.sub(
        r'(?ms)^`{3,}[^\n]*\n.*?^`{3,}\s*$',
        protect,
        markdown,
    )
    markdown = re.sub(r'(?P<fence>`+)([^\n]*?)(?P=fence)', protect, markdown)

    def replace_display(match: re.Match[str]) -> str:
        tex = _normalize_arxiv_math_tex(
            match.group(1).strip(),
            display=True,
        )
        if not tex:
            return match.group(0)
        return _format_arxiv_display_math(tex)

    markdown = re.sub(
        r'\$\$\s*([\s\S]*?)\s*\$\$',
        replace_display,
        markdown,
    )

    for placeholder, block in protected_blocks.items():
        markdown = markdown.replace(placeholder, block)
    return markdown


def _rewrite_markdown_inline_math(markdown: str) -> str:
    protected_blocks: dict[str, str] = {}

    def protect(match: re.Match[str]) -> str:
        placeholder = (
            f'ARXIVMARKDOWNPROTECTED{len(protected_blocks):06d}'
        )
        protected_blocks[placeholder] = match.group(0)
        return placeholder

    markdown = re.sub(
        r'(?ms)^`{3,}[^\n]*\n.*?^`{3,}\s*$',
        protect,
        markdown,
    )
    markdown = re.sub(r'\$\$\n?[\s\S]*?\n?\$\$', protect, markdown)
    markdown = re.sub(r'(?P<fence>`+)([^\n]*?)(?P=fence)', protect, markdown)

    def replace_inline(match: re.Match[str]) -> str:
        tex = _normalize_arxiv_math_tex(
            match.group(1).strip(),
            display=False,
        )
        formatted = _format_arxiv_inline_math(tex)
        if (
            not formatted
            or (
                formatted.startswith('$')
                and formatted.endswith('$')
            )
        ):
            return match.group(0)
        if (
            match.end() < len(match.string)
            and match.string[match.end()] == '$'
            and not formatted.endswith(' ')
        ):
            formatted = f'{formatted} '
        return formatted

    markdown = re.sub(
        r'(?<!\\)\$([^$\n]+?)(?<!\\)\$',
        replace_inline,
        markdown,
    )

    for placeholder, block in protected_blocks.items():
        markdown = markdown.replace(placeholder, block)

    return markdown


def _normalize_arxiv_publisher_metadata(markdown: str) -> str:
    markdown = re.sub(r'(?m)^[ \t]*\\msc[ \t]*$', '###### MSC:', markdown)
    markdown = re.sub(
        r'(?m)^[ \t]*\\(?:VOLUME|NUMBER|YEAR)\d+[ \t]*\n?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\DOI(https?://\S+)[ \t]*$',
        r'[DOI](\1)',
        markdown,
    )
    markdown = re.sub(r'(?m)^[ \t]*\{paper\}[ \t]*\n?', '', markdown)
    return markdown


def _normalize_arxiv_latex_metadata(markdown: str) -> str:
    markdown = re.sub(
        r'(?m)^[ \t]*\\newaliascnt[^\n]*\n?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\aliascntreset[^\n]*\n?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\cmsNoteHeader[ \t]*\n'
        r'(?:[ \t]*[A-Z0-9-]+[ \t]*\n)?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\tensordelimiter[ \t]*\n'
        r'(?:[ \t]*[?†‡*]+[ \t]*\n)*',
        '',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^[ \t]*\\(?:pubdiscuss|published|introduction)[ \t]*\n?',
        '',
        markdown,
    )
    markdown = markdown.replace(r'\published', '')
    markdown = markdown.replace(r'\pubdiscuss', '')
    markdown = markdown.replace(r'\introduction', '')
    markdown = re.sub(
        r'(?m)^[ \t]*\[\s*\\compact\s*\][ \t]*\n?',
        '',
        markdown,
    )
    markdown = re.sub(
        r'\[\^\\faExternalLink\]\(([^)\n]+)\)',
        r' [link](\1)',
        markdown,
    )
    markdown = re.sub(r'\\Author(?:\[[^\]]*\])*', '\n', markdown)
    markdown = re.sub(r'\\(?:cmsAuthorMark|cmsorcid|orcidlink)[0-9-]*', '', markdown)
    markdown = re.sub(r'\[\d+\]\[[^\]]+\]', '', markdown)
    markdown = re.sub(r'(?m)^[ \t]*(\d+)\](?=\S)', '', markdown)
    markdown = _normalize_arxiv_affiliation_blocks(markdown)
    markdown = re.sub(r'(?m)^[ \t]*\\(?:cmsinstitute)[ \t]*\n?', '\n', markdown)
    markdown = re.sub(r'\n{4,}', '\n\n\n', markdown)
    return markdown


def _normalize_arxiv_affiliation_blocks(markdown: str) -> str:
    pattern = re.compile(
        r'(?ms)^[ \t]*\\affiliation[ \t]*\n+'
        r'(?P<body>.*?)(?=^[ \t]*\\affiliation\b|^#{1,6}\s|\Z)',
    )

    def replace(match: re.Match[str]) -> str:
        body = match.group('body').strip()
        if not body:
            return '\n'
        body = re.sub(r'^\[[^\]]+\]', '', body)
        body = body.replace('\n', ' ')
        body = body.replace(r'\&', '&')
        body = re.sub(r'(?<!\\)\$\\\$\s*', '& ', body)
        body = re.sub(r'\b[a-zA-Z]+=', '', body)
        body = re.sub(r'\s*,\s*', ', ', body)
        body = re.sub(r'\s+', ' ', body).strip(' ,')
        if not body:
            return '\n'
        return f'\n{body}\n\n'

    return pattern.sub(replace, markdown)


def _normalize_arxiv_list_markers(markdown: str) -> str:
    markdown = re.sub(
        r'(?m)^([ \t]*[-*+])\s+[•●◦∙–-]\s*$\n\n[ \t]{2,}',
        r'\1 ',
        markdown,
    )
    markdown = re.sub(
        r'(?m)^([ \t]*\d+\.)\s+\d+\.\s*$\n\n[ \t]{3,}',
        r'\1 ',
        markdown,
    )
    return markdown


def _clean_arxiv_fenced_code_math(markdown: str) -> str:
    def replace_block(match: re.Match[str]) -> str:
        opening, code, closing = match.groups()
        code = re.sub(
            r'(?<!\\)\$([^$\n]+?)(?<!\\)\$',
            lambda item: _plain_text_arxiv_code_math(item.group(1)),
            code,
        )
        return f'{opening}{code}{closing}'

    return re.sub(
        r'(?ms)^(`{3,}[^\n]*\n)(.*?)(^`{3,}\s*$)',
        replace_block,
        markdown,
    )


def _plain_text_arxiv_code_math(tex: str) -> str:
    tex = tex.strip()
    plain = _plain_text_simple_arxiv_math(
        tex,
        allow_large_operators=True,
        max_length=180,
    )
    if plain is None:
        plain = _plain_text_loose_arxiv_math(tex)
    if plain is not None:
        return plain

    fallback = tex.replace('\\', '')
    fallback = fallback.replace('{', '').replace('}', '')
    return re.sub(r'\s+', ' ', fallback).strip()


def _drop_empty_markdown_images(markdown: str) -> str:
    return re.sub(r'(?m)^[ \t]*!\[[^\]\n]*\]\(\)[ \t]*\n?', '', markdown)


def _normalize_markdown_image_alts(markdown: str) -> str:
    return re.sub(
        r'!\[\[([^\]\n]+)\]\]\(([^)\n]+)\)',
        r'![\1](\2)',
        markdown,
    )


def _demote_dense_inline_math(markdown: str) -> str:
    inline_matches = list(re.finditer(r'(?<!\\)\$([^$\n]+?)(?<!\\)\$', markdown))
    display_count = len(re.findall(r'\$\$[\s\S]*?\$\$', markdown))
    renderer_count = len(inline_matches) + display_count
    renderer_target = 100
    if renderer_count <= 115:
        return markdown

    def replace_inline(match: re.Match[str]) -> str:
        nonlocal renderer_count
        if renderer_count <= renderer_target:
            return match.group(0)

        tex = match.group(1).strip()
        plain = _plain_text_simple_arxiv_math(
            tex,
            allow_large_operators=False,
            max_length=180,
        )
        if plain is None:
            plain = _plain_text_loose_arxiv_math(tex)
        if plain is None:
            return match.group(0)

        renderer_count -= 1
        return plain

    return re.sub(
        r'(?<!\\)\$([^$\n]+?)(?<!\\)\$',
        replace_inline,
        markdown,
    )


def _demote_dense_display_math(markdown: str) -> str:
    inline_count = len(re.findall(r'(?<!\\)\$[^$\n]+?(?<!\\)\$', markdown))
    display_matches = list(re.finditer(r'\$\$\n?([\s\S]*?)\n?\$\$', markdown))
    display_count = len(display_matches)
    renderer_count = inline_count + display_count
    renderer_target = 95
    has_github_hostile_display = any(
        _looks_github_hostile_arxiv_display_math(match.group(1).strip())
        for match in display_matches
    )
    if (
        not has_github_hostile_display
        and renderer_count <= 105
        and display_count <= 95
    ):
        return markdown

    structured_markers = (
        r'\begin',
        r'\left',
        r'\right',
        r'\frac',
        r'\sqrt',
        r'\sum',
        r'\prod',
        r'\int',
        r'\lim',
        r'\mathbf',
        r'\mathbb',
        r'\mathcal',
        r'\mathrm',
        r'\operatorname',
        r'\overline',
        r'\widehat',
        r'\widetilde',
        r'\\',
        '&',
    )

    def replace_display(
        match: re.Match[str],
        *,
        allow_structured: bool,
    ) -> str:
        nonlocal renderer_count
        tex = match.group(1).strip()
        github_hostile = _looks_github_hostile_arxiv_display_math(tex)
        if renderer_count <= renderer_target and not github_hostile:
            return match.group(0)
        if _should_preserve_arxiv_display_math(tex):
            return match.group(0)
        if (
            not github_hostile
            and
            not allow_structured
            and (
                len(tex) > 80
                or any(marker in tex for marker in structured_markers)
                or tex.count('_') + tex.count('^') > 2
            )
        ):
            return match.group(0)
        plain = _plain_text_display_arxiv_math(tex)
        if plain is None:
            return match.group(0)
        renderer_count -= 1
        return f'\n\n{plain}\n\n'

    markdown = re.sub(
        r'\$\$\n?([\s\S]*?)\n?\$\$',
        lambda match: replace_display(match, allow_structured=False),
        markdown,
    )
    if renderer_count <= renderer_target:
        return markdown
    return re.sub(
        r'\$\$\n?([\s\S]*?)\n?\$\$',
        lambda match: replace_display(match, allow_structured=True),
        markdown,
    )


def _looks_github_hostile_arxiv_display_math(tex: str) -> bool:
    tex = html_lib.unescape(tex or '')
    length = len(tex)
    if not tex:
        return False

    if r'\begin{split}' in tex:
        return True
    if r'\begin{array}' in tex and length > 420:
        return True

    sum_count = tex.count(r'\sum')
    frac_count = tex.count(r'\frac')
    binom_count = tex.count(r'\binom')
    left_right_count = tex.count(r'\left') + tex.count(r'\right')
    bold_count = tex.count(r'\mathbf')
    command_count = len(re.findall(r'\\[A-Za-z]+', tex))

    if length > 1800 and command_count >= 12:
        return True
    if length > 850 and command_count >= 20:
        return True
    if length > 600 and frac_count >= 6:
        return True
    if length > 500 and bold_count >= 10:
        return True
    if length > 220 and sum_count >= 4 and frac_count >= 3:
        return True
    if length > 140 and sum_count >= 3 and binom_count >= 1:
        return True
    if length > 250 and sum_count >= 5:
        return True
    if length > 450 and left_right_count >= 6 and frac_count >= 2:
        return True
    return False


def _plain_text_display_arxiv_math(tex: str) -> Optional[str]:
    plain = _plain_text_simple_arxiv_math(
        tex,
        allow_large_operators=True,
        max_length=2400,
    )
    if plain is None:
        plain = _plain_text_loose_arxiv_math(tex, max_length=4000)
    return plain


def _should_preserve_arxiv_display_math(tex: str) -> bool:
    return (
        'The product' in tex
        or (
            r'\mathbf{b}_{s,t}[i]' in tex
            and r'i_{t-1}=1' in tex
            and r'\prod' not in tex
        )
    )


def _plain_text_loose_arxiv_math(
    tex: str,
    *,
    max_length: int = 1600,
) -> Optional[str]:
    value = _flatten_arxiv_math_environments(tex)
    value = value.replace(r'\ignorespaces', ' ')
    value = re.sub(
        r'\\begin\{(?:array|cases|bmatrix|pmatrix|matrix|gathered)\}'
        r'(?:\{[^{}]*\})?',
        ' ',
        value,
    )
    value = re.sub(
        r'\\end\{(?:array|cases|bmatrix|pmatrix|matrix|gathered)\}',
        ' ',
        value,
    )
    value = re.sub(
        r'\\frac\{([^{}]+)\}\{([^{}]+)\}',
        lambda match: f'({match.group(1)})/({match.group(2)})',
        value,
    )
    value = re.sub(r'\\sqrt\{([^{}]+)\}', r'√\1', value)
    value = re.sub(r'\\aas@@fstack\{([^{}]+)\}', r'\1', value)
    value = re.sub(r'\\boldmath\s*([A-Za-z])', r'\1', value)
    value = re.sub(
        r'\\(?:text|textbf|textsf|textnormal|mathrm|mathbbm)\{([^{}]+)\}',
        r' \1 ',
        value,
    )
    value = re.sub(
        r'\\(?:mathbf|mathbb|mathcal|mathsf)\{([^{}]+)\}',
        r' \1 ',
        value,
    )
    value = re.sub(r'\\operatorname\*?\{([^{}]+)\}', r' \1 ', value)

    replacements = {
        r'\mathbf': '',
        r'\mathbb': '',
        r'\mathbbm': '',
        r'\mathcal': '',
        r'\mathsf': '',
        r'\rm': '',
        r'\mathrm': '',
        r'\textbf': '',
        r'\operatorname': '',
        r'\hat': '',
        r'\bar': '',
        r'\tilde': '',
        r'\widetilde': '',
        r'\underline': '',
        r'\bm': '',
        r'\bf': '',
        r'\cal': '',
        r'\alpha': 'α',
        r'\beta': 'β',
        r'\gamma': 'γ',
        r'\delta': 'δ',
        r'\Delta': 'Δ',
        r'\epsilon': 'ε',
        r'\varepsilon': 'ε',
        r'\kappa': 'κ',
        r'\lambda': 'λ',
        r'\mu': 'μ',
        r'\nu': 'ν',
        r'\phi': 'ϕ',
        r'\varphi': 'φ',
        r'\pi': 'π',
        r'\rho': 'ρ',
        r'\sigma': 'σ',
        r'\tau': 'τ',
        r'\theta': 'θ',
        r'\chi': 'χ',
        r'\omega': 'ω',
        r'\infty': '∞',
        r'\emptyset': '∅',
        r'\in': '∈',
        r'\neq': '≠',
        r'\ne': '≠',
        r'\leqslant': '≤',
        r'\leq': '≤',
        r'\le': '≤',
        r'\geqslant': '≥',
        r'\geq': '≥',
        r'\ge': '≥',
        r'\lt': '<',
        r'\gt': '>',
        r'\subseteq': '⊆',
        r'\backslash': '∖',
        r'\setminus': '∖',
        r'\cup': '∪',
        r'\cap': '∩',
        r'\dotplus': '∔',
        r'\times': '×',
        r'\to': '→',
        r'\forall': '∀',
        r'\longrightarrow': '→',
        r'\rightarrow': '→',
        r'\leftarrow': '←',
        r'\Rightarrow': '⇒',
        r'\left': '',
        r'\right': '',
        r'\triangleright': '▷',
        r'\prime': '′',
        r'\sum': 'Σ',
        r'\prod': 'Π',
        r'\int': '∫',
        r'\lim': 'lim',
        r'\max': 'max',
        r'\min': 'min',
        r'\exp': 'exp',
        r'\ln': 'ln',
        r'\log': 'log',
        r'\dots': '…',
        r'\ldots': '…',
        r'\langle': '⟨',
        r'\rangle': '⟩',
        r'\lceil': '⌈',
        r'\rceil': '⌉',
        r'\lfloor': '⌊',
        r'\rfloor': '⌋',
        r'\lbrace': '{',
        r'\rbrace': '}',
        r'\Vert': '‖',
        r'\lVert': '‖',
        r'\rVert': '‖',
        r'\mid': '|',
        r'\cdot': '·',
        r'\#': '#',
        r'\NN': 'ℕ',
        r'\QQ': 'ℚ',
        r'\RR': 'ℝ',
        r'\SS': '𝕊',
        r'\ZZ': 'ℤ',
        r'\wzmZZ': 'ℤₘ₀',
        r'\maxid': 'maxid',
        r'\rint': 'rint',
        r'\princfilter': 'princfilter',
        r'\quad': ' ',
        r'\qquad': ' ',
        r'\enspace': ' ',
        r'\,': ' ',
        r'\;': ' ',
        r'\:': ' ',
        r'\!': '',
        r'\degree': '°',
        r'\overline': '',
    }
    value = _replace_arxiv_tex_commands(value, replacements)

    value = re.sub(r'\\[A-Za-z]+\*?', '', value)
    value = value.replace('\\', '')
    value = value.replace('{', '').replace('}', '')
    value = value.replace('&', ' ')
    value = re.sub(r'\s+', ' ', value).strip()
    if not value or len(value) > max_length:
        return None
    return value


def _convert_arxiv_equation_tables(lines: list[str]) -> list[str]:
    converted = []
    index = 0

    while index < len(lines):
        if _split_arxiv_markdown_table_row(lines[index]) is None:
            converted.append(lines[index])
            index += 1
            continue

        block = []
        while (
            index < len(lines)
            and _split_arxiv_markdown_table_row(lines[index]) is not None
        ):
            block.append(lines[index])
            index += 1

        equation = _convert_arxiv_equation_table_block(block)
        converted.extend(equation if equation is not None else block)

    return converted


def _convert_arxiv_equation_table_block(
    lines: list[str],
) -> Optional[list[str]]:
    if len(lines) < 3:
        return None

    header = _split_arxiv_markdown_table_row(lines[0])
    separator = _split_arxiv_markdown_table_row(lines[1])
    if (
        header is None
        or separator is None
        or not _is_empty_arxiv_table_row(header)
        or not _is_separator_arxiv_table_row(separator)
    ):
        return None

    converted = []
    for line in lines[2:]:
        cells = _split_arxiv_markdown_table_row(line)
        if cells is None:
            return None
        if (
            _is_empty_arxiv_table_row(cells)
            or _is_separator_arxiv_table_row(cells)
        ):
            continue

        equation = _format_arxiv_equation_table_row(cells)
        if equation is None:
            return None
        if converted:
            converted.append('')
        converted.extend(equation)

    return converted or []


def _split_arxiv_markdown_table_row(line: str) -> Optional[list[str]]:
    stripped = line.strip()
    if not stripped.startswith('|') or not stripped.endswith('|'):
        return None

    body = stripped[1:-1]
    cells = []
    current = []
    in_code_math = False
    in_inline_math = False
    index = 0
    while index < len(body):
        if body.startswith('$`', index):
            in_code_math = True
            current.append('$`')
            index += 2
            continue
        if in_code_math and body.startswith('`$', index):
            in_code_math = False
            current.append('`$')
            index += 2
            continue
        if body[index] == '$' and not _is_escaped_markdown_char(body, index):
            in_inline_math = not in_inline_math
            current.append(body[index])
            index += 1
            continue
        if (
            body[index] == '|'
            and not in_code_math
            and not in_inline_math
            and not _is_escaped_markdown_char(body, index)
        ):
            cells.append(''.join(current))
            current = []
        else:
            current.append(body[index])
        index += 1

    cells.append(''.join(current))
    return cells


def _is_escaped_markdown_char(text: str, index: int) -> bool:
    backslashes = 0
    cursor = index - 1
    while cursor >= 0 and text[cursor] == '\\':
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def _normalize_blank_header_tables(lines: list[str]) -> list[str]:
    converted = []
    index = 0
    while index < len(lines):
        if _split_arxiv_markdown_table_row(lines[index]) is None:
            converted.append(lines[index])
            index += 1
            continue

        block = []
        while (
            index < len(lines)
            and _split_arxiv_markdown_table_row(lines[index]) is not None
        ):
            block.append(lines[index])
            index += 1
        converted.extend(_normalize_blank_header_table_block(block))
    return converted


def _normalize_blank_header_table_block(lines: list[str]) -> list[str]:
    if len(lines) < 2:
        return lines

    header = _split_arxiv_markdown_table_row(lines[0])
    separator = _split_arxiv_markdown_table_row(lines[1])
    if (
        header is None
        or separator is None
        or not _is_empty_arxiv_table_row(header)
        or not _is_separator_arxiv_table_row(separator)
    ):
        return lines

    rows = []
    for line in lines[2:]:
        cells = _split_arxiv_markdown_table_row(line)
        if cells is None:
            continue
        if (
            _is_empty_arxiv_table_row(cells)
            or _is_separator_arxiv_table_row(cells)
        ):
            continue
        rows.append(line)

    if not rows:
        return []

    if len(rows) == 1:
        cells = _split_arxiv_markdown_table_row(rows[0])
        if cells is None:
            return []
        equation = _format_arxiv_equation_table_row(cells)
        if equation is not None:
            return equation
        text = _format_arxiv_blank_header_table_row_as_text(cells)
        return [text] if text else []

    first_row = _split_arxiv_markdown_table_row(rows[0])
    if first_row is None or len(first_row) != len(separator):
        separator_line = _make_arxiv_markdown_separator(len(first_row or []))
    else:
        separator_line = lines[1]

    return [rows[0], separator_line, *rows[1:]]


def _is_empty_arxiv_table_row(cells: list[str]) -> bool:
    return all(not cell.strip() for cell in cells)


def _is_separator_arxiv_table_row(cells: list[str]) -> bool:
    return all(re.fullmatch(r':?-{3,}:?', cell.strip()) for cell in cells)


def _make_arxiv_markdown_separator(cell_count: int) -> str:
    if cell_count <= 0:
        return ''
    return '| ' + ' | '.join('---' for _ in range(cell_count)) + ' |'


def _format_arxiv_blank_header_table_row_as_text(cells: list[str]) -> str:
    parts = []
    for cell in cells:
        value = cell.strip()
        if not value:
            continue
        value = re.sub(
            r'\$`([^`]+)`\$',
            _format_arxiv_table_math_cell,
            value,
        )
        parts.append(value)
    return ' '.join(parts)


def _demote_arxiv_table_inline_math(lines: list[str]) -> list[str]:
    converted = []
    for line in lines:
        if _split_arxiv_markdown_table_row(line) is None:
            converted.append(line)
            continue
        line = re.sub(
            r'\$`([^`]+)`\$',
            _format_arxiv_table_math_cell,
            line,
        )
        line = re.sub(
            r'\$([^$\n]+)\$',
            _format_arxiv_table_math_cell,
            line,
        )
        converted.append(line)
    return converted


def _normalize_arxiv_markdown_table_widths(lines: list[str]) -> list[str]:
    converted = []
    index = 0
    while index < len(lines):
        if _split_arxiv_markdown_table_row(lines[index]) is None:
            converted.append(lines[index])
            index += 1
            continue

        block = []
        while (
            index < len(lines)
            and _split_arxiv_markdown_table_row(lines[index]) is not None
        ):
            block.append(lines[index])
            index += 1

        converted.extend(_normalize_arxiv_markdown_table_block_widths(block))
    return converted


def _normalize_arxiv_markdown_table_block_widths(
    lines: list[str],
) -> list[str]:
    cell_rows = [
        _split_arxiv_markdown_table_row(line)
        for line in lines
    ]
    if not cell_rows or any(cells is None for cells in cell_rows):
        return lines

    rows = [cells for cells in cell_rows if cells is not None]
    column_count = max((len(cells) for cells in rows), default=0)
    if column_count <= 0 or all(len(cells) == column_count for cells in rows):
        return lines

    normalized = []
    for cells in rows:
        padded = cells + [''] * (column_count - len(cells))
        if _is_separator_arxiv_table_row(cells):
            normalized.append(_make_arxiv_markdown_separator(column_count))
        else:
            normalized.append(_format_arxiv_markdown_table_row(padded))
    return normalized


def _format_arxiv_table_math_cell(match: re.Match[str]) -> str:
    tex = _normalize_arxiv_math_tex(
        match.group(1).strip(),
        display=False,
    )
    tex = re.sub(r'^\\displaystyle\s*', '', tex)
    # Table escaping turns literal math pipes into \|; true TeX \| has already
    # been normalized to \Vert before this markdown cleanup pass.
    tex = tex.replace(r'\|', '|')
    plain = _plain_text_simple_arxiv_math(
        tex,
        allow_large_operators=True,
        max_length=900,
    )
    if plain is not None:
        return plain.replace('|', r'\|')
    escaped_tex = _escape_arxiv_table_math_tex(tex)
    return _format_arxiv_inline_math_delimited(escaped_tex)


def _escape_arxiv_table_math_tex(tex: str) -> str:
    return tex.replace('|', r'\vert ')


def _format_arxiv_equation_table_row(
    cells: list[str],
) -> Optional[list[str]]:
    tags = []
    tex_parts = []
    for cell in cells:
        value = cell.strip()
        if not value:
            continue
        if re.fullmatch(r'\([A-Za-z0-9.]+\)', value):
            tags.append(value)
            continue
        match = re.fullmatch(r'\$`([\s\S]+)`\$', value)
        if not match:
            match = re.fullmatch(r'\$([\s\S]+)\$', value)
        if match:
            tex = match.group(1).strip()
            tex = re.sub(r'^\\displaystyle\s*', '', tex)
            tex_parts.append(tex)
            continue
        return None

    if len(tags) > 1 or not tex_parts:
        return None

    tex_blocks = _split_arxiv_long_display_math(r'\quad '.join(tex_parts))
    converted = []
    for block in tex_blocks:
        converted.extend([
            '$$',
            block,
            '$$',
            '',
        ])
    if tags:
        converted.append(tags[0])
    return converted


ImageProcessor = Callable[[object], Awaitable[None]]


def _prepare_arxiv_html_root(
    html: str,
    source_url: str,
) -> tuple[object, dict[str, str]]:
    soup = BeautifulSoup(html, 'html.parser')
    base_url = _resolve_arxiv_html_base_url(soup, source_url)
    root = _select_arxiv_html_root(soup)
    math_replacements: dict[str, str] = {}

    def register_math_replacement(replacement: str) -> str:
        placeholder = _math_placeholder(len(math_replacements))
        math_replacements[placeholder] = replacement
        return placeholder

    _replace_arxiv_algorithm_figures(root, register_math_replacement)
    _clean_arxiv_html_root(root)
    _absolute_arxiv_html_links(root, base_url)
    _normalize_arxiv_image_alt_texts(root)
    _replace_arxiv_inline_svg_figures(root)
    _bind_arxiv_figure_image_alts(root)
    _bind_arxiv_adjacent_caption_image_alts(root)
    _replace_arxiv_math_nodes(
        root,
        register=register_math_replacement,
        include_algorithm_figures=False,
    )
    return root, math_replacements


def _render_arxiv_html_root(
    root: object,
    math_replacements: dict[str, str],
) -> str:
    markdown = html_to_markdown(
        str(root),
        heading_style='ATX',
        bullets='-',
    )
    for placeholder, replacement in math_replacements.items():
        markdown = markdown.replace(placeholder, replacement)
    markdown = LATEX_SIZE_COMMAND_RE.sub('', markdown)
    markdown = LATEX_RAISEBOX_RE.sub(r'\1', markdown)
    markdown = LATEX_TEXTTT_RE.sub(r'\\mathrm{\1}', markdown)
    markdown = _clean_markdown_text(markdown)
    return _normalize_markdown_image_alts(markdown)


def _validate_arxiv_html_content(html: str) -> None:
    soup = BeautifulSoup(html, 'html.parser')
    _select_arxiv_html_root(soup)


async def parse_arxiv_html_to_markdown(
    html: str,
    source_url: str,
    *,
    image_processor: Optional[ImageProcessor] = None,
) -> str:
    """Parse official arXiv/ar5iv HTML into normalized Markdown.

    This function is intentionally storage-agnostic: it does not upload to GCS,
    write images to disk, or cache markdown. Callers that need image rewriting
    can provide an async ``image_processor`` hook that mutates the cleaned
    BeautifulSoup root before markdown conversion.
    """
    root, math_replacements = await _HTML_PARSE_EXECUTOR.run(
        _prepare_arxiv_html_root,
        html,
        source_url,
    )

    if image_processor is not None:
        await image_processor(root)

    return await _HTML_PARSE_EXECUTOR.run(
        _render_arxiv_html_root,
        root,
        math_replacements,
    )


async def download_arxiv_html(
    paper_id: str,
    versions: Optional[Sequence[Union[int, str]]] = None,
    timeout: Union[float, tuple] = ARXIV_HTML_TIMEOUT,
) -> tuple[str, str]:
    """Download official arXiv/ar5iv HTML for a paper id.

    Returns ``(html, resolved_source_url)``. The function tries requested
    versions first and falls back across official arXiv HTML and ar5iv.
    """
    errors = []
    for url in _iter_arxiv_html_urls(paper_id, versions):
        try:
            response = await fetch_async(
                url,
                timeout=timeout,
                rate_limit_key='arxiv_html',
                rate_limit_seconds=0.5,
                rate_limit_priority=FOREGROUND_PRIORITY,
            )
            content_type = response.headers.get('Content-Type', '').lower()
            if 'text/html' not in content_type:
                raise RuntimeError(
                    f'Unexpected content type {content_type or "unknown"}'
                )
            await _HTML_PARSE_EXECUTOR.run(
                _validate_arxiv_html_content,
                response.text,
            )
            return response.text, str(response.url)
        except Exception as exc:
            errors.append(f'{url}: {exc}')
            logger.debug('arXiv HTML fetch failed url=%s error=%s', url, exc)

    detail = '; '.join(errors[-3:])
    raise RuntimeError(f'No arXiv HTML available for {paper_id}. {detail}')


_download_arxiv_html = download_arxiv_html


# async def html_and_parse_arxiv_markdown(
#     paper_id: str,
#     versions: Optional[Sequence[Union[int, str]]] = None,
#     *,
#     image_processor: Optional[ImageProcessor] = None,
#     timeout: Union[float, tuple] = ARXIV_HTML_TIMEOUT,
# ) -> tuple[str, str]:
#     """Download official arXiv HTML and parse it into normalized Markdown."""
#     html, source_url = await download_arxiv_html(
#         paper_id,
#         versions=versions,
#         timeout=timeout,
#     )
#     markdown = await parse_arxiv_html_to_markdown(
#         html,
#         source_url,
#         image_processor=image_processor,
#     )
#     return markdown, source_url


__all__ = [
    'ARXIV_HTML_TIMEOUT',
    'build_arxiv_html_url',
    'download_arxiv_html',
    'is_arxiv_latexml_error_markdown',
    'is_arxiv_latexml_error_page',
    'parse_arxiv_html_to_markdown',
]
