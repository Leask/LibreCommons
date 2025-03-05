import hashlib
import mwparserfromhell
import wikitextparser as wtp
import xml.etree.ElementTree as etree
import time
from xml.dom import minidom
import sys
import pypandoc
import re

# Path to the Wikipedia dump file
pathWikiXML = '/Volumes/Betty/Datasets/enwiki-20250201-pages-articles-multistream.xml'


# def pretty_print_element(elem):
#     raw_string = etree.tostring(elem, encoding='unicode')
#     parsed = minidom.parseString(raw_string)
#     print(parsed.toprettyxml(indent="  "))


def fix_a(html_content, base_url="https://en.wikipedia.org/wiki/"):
    # 匹配带有 class="wikilink" 的链接
    pattern = r'<a href="([^"]+)" class="wikilink"[^>]*?>(.+?)</a>'

    def replace_link(match):
        href = match.group(1)
        text = match.group(2)

        # 处理特殊命名空间链接
        if ':' in href and not href.startswith(('http://', 'https://', 'File:', 'Category:')):
            namespace, page = href.split(':', 1)
            full_url = f"{base_url}{namespace}:{page.replace(' ', '_')}"
        elif not href.startswith(('http://', 'https://')):
            full_url = f"{base_url}{href.replace(' ', '_')}"
        else:
            full_url = href

        return f'[{text}]({full_url})'

    return re.sub(pattern, replace_link, html_content)


def convert_with_parser(wikitext, base_url="https://en.wikipedia.org/wiki/"):
    parsed = mwparserfromhell.parse(wikitext)

    for link in parsed.filter_wikilinks():
        if link.text:
            # [[Page|Text]] format
            replacement = f"[{link.text}]({base_url}{str(link.title).replace(' ', '_')})"
        else:
            # [[Page]] format
            replacement = f"[{link.title}]({base_url}{str(link.title).replace(' ', '_')})"
        wikitext = wikitext.replace(str(link), replacement)
    return wikitext


def fix_img(markdown):
    """
    将 HTML 图片标签转换为 Markdown 格式，并补全图片路径
    """
    # 匹配 HTML 图片标签
    pattern = r'<img[^>]*>'
    src_pattern = r'src=(["\'])(.*?)\1'
    title_pattern = r'title=(["\'])(.*?)\1'
    alt_pattern = r'alt=(["\'])(.*?)\1'

    def replace_img(match):
        src_match = re.search(src_pattern, match[0])
        title_match = re.search(title_pattern, match[0])
        alt_match = re.search(alt_pattern, match[0])

        src = src_match.group(2) if src_match else None
        title = title_match.group(2) if title_match else None
        alt = alt_match.group(2) if alt_match else None

        full_src = complete_image_path(src)
        return f'[![{title or alt or src}]({full_src[0]})]({full_src[1]})'

    # 替换所有图片标签
    return re.sub(pattern, replace_img, markdown)


def complete_image_path(src):
    if src.startswith(('http://', 'https://')):
        return src

    # 清理文件名
    filename = src.replace(' ', '_')

    md5hash = hashlib.md5(filename.encode('utf-8')).hexdigest()

    return (
        f"https://upload.wikimedia.org/wikipedia/commons/{md5hash[0]}/{md5hash[0:2]}/{filename}",
        f'https://commons.wikimedia.org/wiki/File:{filename}'
    )


def fix_urls(markdown):
    markdown = fix_a(markdown)
    markdown = fix_img(markdown)
    return markdown


def wikitext_to_markdown(text):
    # 使用 wikitextparser 处理模板
    parsed = wtp.parse(text)

    # 可以在这里处理模板
    for template in parsed.templates:
        # 如果需要，可以自定义处理某些模板
        pass

    # 使用 pandoc 转换为 Markdown
    markdown = pypandoc.convert_text(
        str(parsed),
        'gfm',  # Output format
        format='mediawiki',  # Input format
        extra_args=['--wrap=none']  # Optional arguments
    )

    return fix_urls(markdown)


# def convert_with_pypandoc(wikitext_content):
#     # https://pandoc.org/MANUAL.html#markdown-variants
#     try:
#         markdown = pypandoc.convert_text(
#             wikitext_content,
#             'gfm',  # Output format
#             format='mediawiki',  # Input format
#             extra_args=['--wrap=none']  # Optional arguments
#         )
#         return clean_wiki_links(markdown)
#     except Exception as e:
#         print(f"Conversion error: {e}")
#         print(wikitext_content)
#         return wikitext_content


def parse_wikipedia_dump(file_path):
    """
    Parse the Wikipedia XML dump and extract titles and content of articles.
    """

    totalCount = 0
    articleCount = 0
    redirectCount = 0
    templateCount = 0
    title = None
    start_time = time.time()

    def hms_string(sec_elapsed):
        h = int(sec_elapsed / (60 * 60))
        m = int((sec_elapsed % (60 * 60)) / 60)
        s = sec_elapsed % 60
        return "{}:{:>02}:{:>05.2f}".format(h, m, s)

    def strip_tag_name(t):
        t = elem.tag
        idx = k = t.rfind("}")
        if idx != -1:
            t = t[idx + 1:]
        return t

    # Open the XML file
    namespaces = {'0': 'Page'}
    item = {}
    for event, elem in etree.iterparse(file_path, events=('start', 'end')):
        tname = strip_tag_name(elem.tag)
        if event == 'start':
            if tname == 'page':
                # sys.exit()
                item = {
                    'id': None,
                    'title': '',
                    'redirect': '',
                    'contributor': {},
                    'revisionid': None,
                    'parentid': None,
                    'namespace': '',
                    'timestamp': None,
                    'comment': '',
                    'origin': None,
                    'model': None,
                    'format': None,
                    'sha1': None,
                    'text': '',
                }
                in_group = {}
            elif tname == 'namespace' and elem.get('key') != None and elem.text != None:
                namespaces[elem.get('key')] = elem.text
            elif tname in ['revision', 'contributor']:
                in_group[tname] = True
            elif tname == 'id' and elem.text != None:
                id = int(elem.text)
                if in_group.get('contributor'):
                    item['contributor']['id'] = id
                elif in_group.get('revision'):
                    item['revisionid'] = id
                else:
                    item['id'] = id
            elif tname == 'username' and elem.text != None:
                if in_group['contributor']:
                    item['contributor']['username'] = elem.text
            elif tname == 'redirect':
                item['redirect'] = elem.get('title') or ''
            elif tname == 'ns' and elem.text != None:
                item['namespace'] = namespaces.get(elem.text) \
                    or namespaces['0']
            elif tname == 'parentid' and elem.text != None:
                item['parentid'] = int(elem.text)
            elif tname in [
                'timestamp', 'origin', 'model', 'format', 'sha1', 'title',
            ] and elem.text != None:
                item[tname] = elem.text.strip()
            elif tname in ['comment', 'text'] and elem.text != None:
                if item['id'] is not None:
                    if int(item['id']) < 911:
                        continue
                    elif int(item['id']) > 911:
                        sys.exit()
                item[tname] = wikitext_to_markdown(elem.text).strip()
        elif tname == 'page':
            print(item)
        elem.clear()

    elapsed_time = time.time() - start_time

    print("Total pages: {:,}".format(totalCount))
    print("Template pages: {:,}".format(templateCount))
    print("Article pages: {:,}".format(articleCount))
    print("Redirect pages: {:,}".format(redirectCount))
    print("Elapsed time: {}".format(hms_string(elapsed_time)))


if __name__ == "__main__":
    parse_wikipedia_dump(pathWikiXML)
