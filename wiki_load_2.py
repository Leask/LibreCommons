import hashlib
import wikitextparser as wtp
import xml.etree.ElementTree as etree
import time
import sys
import pypandoc
import re

# Path to the Wikipedia dump file
pathWikiXML = '/Volumes/Betty/Datasets/enwiki-20250201-pages-articles-multistream.xml'

BASE_URL = "https://en.wikipedia.org/wiki/"
COMMONS_URL = "https://commons.wikimedia.org/wiki/"


def html_to_markdown_inline(text):
    text = re.sub(r'<em>(.*?)</em>', r'*\1*', text)
    text = re.sub(r'<strong>(.*?)</strong>', r'**\1**', text)
    text = re.sub(r'<strike>(.*?)</strike>', r'~~\1~~', text)
    text = re.sub(r'<code>(.*?)</code>', r'`\1`', text)
    return text


def convert_wikilinks(text, base_url=BASE_URL, commons_url=COMMONS_URL):
    media_namespaces = ['file', 'image', 'media', 'timedtext']
    if text.startswith('c:'):
        return f"{commons_url}{text[2:].replace(' ', '_')}"
    if ':' in text:
        namespace, page_name = text.split(':', 1)
        namespace = namespace.lower()
        if namespace == 'commons':
            if ':' in page_name:
                return f"{commons_url}{page_name.replace(' ', '_')}"
            else:
                return f"{commons_url}{text.replace(' ', '_')}"
        if namespace in media_namespaces:
            return f"{commons_url}File:{page_name.replace(' ', '_')}"
        elif namespace in ['category']:
            return f"{base_url}Category:{page_name.replace(' ', '_')}"
        return f"{base_url}{text.replace(' ', '_')}"
    return f"{base_url}{text.replace(' ', '_')}"


def fix_a(markdown, base_url=BASE_URL):
    pattern = r'<a[^>]*>(.+?)</a>'

    def replacer(match):
        link_text = html_to_markdown_inline(match.group(1))
        href_pattern = r'href=["\'](.+?)["\']'
        class_pattern = r'class=["\'](.+?)["\']'
        title_pattern = r'title=["\'](.+?)["\']'
        href_match = re.search(href_pattern, match[0])
        title_match = re.search(title_pattern, match[0])
        class_match = re.search(class_pattern, match[0])
        href = ori_href = href_match.group(1) if href_match else None
        title = title_match.group(1) if title_match else None
        sclass = class_match.group(1) if class_match else None
        if sclass == 'wikilink' and not ori_href.startswith(('http://', 'https://')):
            href = convert_wikilinks(ori_href)
        text = link_text or title or ori_href or sclass
        return f'[{text}]({href} "{text}")'

    return re.sub(pattern, replacer, markdown)


def fix_img(markdown):
    pattern = r'<img[^>]*>'
    src_pattern = r'src=["\'](.+?)["\']'
    title_pattern = r'title=["\'](.+?)["\']'
    alt_pattern = r'alt=["\'](.+?)["\']'

    def replacer(match):
        src_match = re.search(src_pattern, match[0])
        title_match = re.search(title_pattern, match[0])
        alt_match = re.search(alt_pattern, match[0])
        src = src_match.group(1) if src_match else None
        title = title_match.group(1) if title_match else None
        alt = alt_match.group(1) if alt_match else None
        full_src = complete_image_path(src)
        text = title or alt or src
        return f'[![{text}]({full_src[0]})]({full_src[1]} "{text}")'

    return re.sub(pattern, replacer, markdown)


def complete_image_path(src):
    if src.startswith(('http://', 'https://')):
        return src

    filename = src.replace(' ', '_')

    md5hash = hashlib.md5(filename.encode('utf-8')).hexdigest()

    return (
        f"https://upload.wikimedia.org/wikipedia/commons/{md5hash[0]}/{md5hash[0:2]}/{filename}",
        f'https://commons.wikimedia.org/wiki/File:{filename}'
    )


def fix_img_2(markdown):
    img_pattern = r'!\[((?:[^\[\]]|(?:\[[^\[\]]*\]))*)\]\(((?:[^()]|(?:\([^()]*\)))*)\)'

    def replace_image_path(match):
        image_path = match.group(2).split(' ')[0]
        if not image_path.startswith(('http://', 'https://')):
            image_path = match[0].replace(
                image_path, complete_image_path(image_path)[0])
        return image_path
    fixed_markdown = re.sub(img_pattern, replace_image_path, markdown)
    return fixed_markdown


def fix_urls(markdown):
    markdown = fix_a(markdown)
    markdown = fix_img(markdown)
    markdown = fix_img_2(markdown)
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
