import datetime
import json
import os
import re

from bs4 import BeautifulSoup
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from lib import logger
from lib.db import execute, query
from lib.env import GlobalConfig
from lib.s3 import get_address_by_key, get_url_by_key
from lib.utilitas import Empty, fetch, sha256

S3_PATH = 'ii-datasets'
SQL_PROCESSED = "processed_storage_id != ''"
EMPTY_OBJECT = '{}'

CC12M_JSONL = {
    'caption': 'caption_llava_short',
    'caption_long': 'caption_llava',
}

I2D_JSON = {
    'origin_hash': 'md5',
}


def split_authors(authors):
    return list(filter(None, [
        re.sub(r'\s+', ' ', x.replace('\n', ' ').strip())
        for x in re.split(r',| and ', authors or '')
    ]))


def extract_image_meta_from_wiki_page(url):
    # demo heml
    # ...
    # <meta property="og:image" content="https://upload.wikimedia.org/wikipedia/commons/f/f8/Cheilopogon_melanurusPCCA20070623-3956B.jpg">
    # <meta property="og:image:width" content="1200">
    # <meta property="og:image:height" content="907">
    # <meta property="og:image" content="https://upload.wikimedia.org/wikipedia/commons/f/f8/Cheilopogon_melanurusPCCA20070623-3956B.jpg">
    # <meta property="og:image:width" content="800">
    # <meta property="og:image:height" content="605">
    # <meta property="og:image:width" content="640">
    # <meta property="og:image:height" content="484">
    # ...
    # Parse HTML content
    try:
        content = fetch(url)
        soup = BeautifulSoup(content, 'html.parser')
        # img = soup.find('img')
        # if img:
        #     return img['src']
        # Find all og:image meta tags and their corresponding width/height
        images = []
        for meta in soup.find_all('meta', property='og:image'):
            img_url = meta.get('content')
            width = meta.find_next('meta', property='og:image:width')
            height = meta.find_next('meta', property='og:image:height')
            if width and height:
                width = int(width.get('content'))
                height = int(height.get('content'))
                area = width * height
                images.append((area, img_url))
        # Get the URL with largest dimensions
        if not images:
            raise Exception("Not able to extract image meta tags!")
        largest_image_url = max(images)[1]
        print(f"Found image in page: {url} => {largest_image_url}")
        return largest_image_url, width, height
    except Exception as e:
        raise Exception(f"Failed to process {url} : {e}")


def map_meta_wikipedia_featured(wiki_meta):
    url, width, height = extract_image_meta_from_wiki_page(
        wiki_meta['image']['url']
    )
    hash = sha256(url)
    return {
        'url': url,
        'caption': wiki_meta['image'].get('caption')
        or wiki_meta['image'].get('image_description')
        or wiki_meta['image'].get('image_parsed_title')
        or wiki_meta['image'].get('image_title')
        or wiki_meta['text'].get('title') or '',
        'caption_long': '',
        'hash': hash,
        'vector': None,
        'origin_hash': os.path.splitext(wiki_meta['image']['filename'])[0],
        'origin_width': width,
        'origin_height': height,
        'origin_storage_id': get_address_by_key(os.path.join(
            RULES['wikipedia_featured']['s3_path'], f"{hash}.jpg"
        )),
        'processed_storage_id': '',
        'processed_width': 0,
        'processed_height': 0,
        'aspect_ratio': width / height if height != 0 else 0,
        'exif': {},
        'meta': {
            'article_id': wiki_meta['text']['id'],
            'article_title': wiki_meta['text']['title'],
            'article_url': wiki_meta['text']['url'],
            # 'article_html': wiki_meta['text']['html'],
            # Exceeds the size limit for the Hatchet API.
            'article_wikitext': wiki_meta['text']['wikitext'],
            'image_description': wiki_meta['image'].get('description', ''),
            'image_heading': wiki_meta['image']['headings'],
            'image_title': wiki_meta['image']['title'],
            'image_parsed_title': wiki_meta['image']['parsed_title'],
            'image_url': wiki_meta['image']['url'],
            'image_features': wiki_meta['image']['features'],
        }
    }


def map_meta_megalith_10m(mg_meta):
    url = mg_meta['url_highres'] or mg_meta['url']
    hash = sha256(url)
    return {
        'url': url,
        'caption': '',
        'caption_long': '',
        'hash': hash,
        'vector': None,
        'origin_hash': '',
        'origin_width': 0,
        'origin_height': 0,
        'origin_storage_id': get_address_by_key(os.path.join(
            RULES['megalith_10m']['s3_path'], f"{hash}.jpg"
        )),
        'processed_storage_id': '',
        'processed_width': 0,
        'processed_height': 0,
        'aspect_ratio': 0,
        'exif': {},
        'meta': {
            'url_lowres': mg_meta['url'],
            'url_source': mg_meta['url_source'],
        }
    }


def map_meta_arxiv(ax_meta):
    if ax_meta.get('abstract_md5') is None:
        hash = sha256(ax_meta['abstract'])
    else:
        hash = ax_meta['abstract_md5']
    resp = {
        'paper_id': ax_meta['id'],
        'submitter': split_authors(ax_meta['submitter']),
        'authors': split_authors(ax_meta['authors']),
        'title': ax_meta['title'],
        'comments': ax_meta['comments'] or '',
        'journal_ref': ax_meta['journal-ref'] or '',
        'doi': ax_meta['doi'] or '',
        'report_no': ax_meta['report-no'] or '',
        'hash': hash,
        'url': f"https://arxiv.org/pdf/{ax_meta['id']}",
        'origin_storage_id': get_address_by_key(os.path.join(
            RULES['arxiv']['s3_path'], f"{hash}.pdf"
        )),
    }
    if ax_meta.get('abstract_md5') is None:
        resp['abstract'] = ax_meta['abstract'] or ''
        resp['license'] = ax_meta['license'] or ''
        resp['categories'] = ax_meta['categories'] or []
        resp['versions'] = ax_meta['versions'] or []
    else:
        resp['categories'] = [ax_meta['categories']] if len(
            ax_meta['categories']) > 0 else []
        resp['versions'] = [
            r['version'] for r in ax_meta['versions']
        ] if len(ax_meta['versions']) > 0 else []
    return resp


RULES = {
    'vintage_450k': {
        'fields': {
            'caption': 'long_caption',
            'origin_hash': 'hash',
            'url': 'image_url',
        },
        's3_path': S3_PATH,
    },
    'cc12m_woman': {
        'fields': CC12M_JSONL,
        's3_path': S3_PATH,
    },
    'cc12m_cleaned': {
        'fields': CC12M_JSONL,
        's3_path': S3_PATH,
    },
    'cc12m': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'pd12m': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'wikipedia_featured': {
        'fields': map_meta_wikipedia_featured,
        's3_path': S3_PATH,
    },
    'megalith_10m': {
        'fields': map_meta_megalith_10m,
        's3_path': S3_PATH,
    },
    'alpha': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'wikipedia_en': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'wikipedia_en_embed': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'arxiv': {
        'fields': map_meta_arxiv,
        's3_path': S3_PATH,
    },
    'arxiv_embed_abstract': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'arxiv_embed_text': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'arxiv_embed_image': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'arxiv_sections': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'arxiv_embed_section_text': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'arxiv_embed_abstract_srv': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'arxiv_embed_section_text_srv': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'medpub': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'medpub_mesh_headings': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'ms_marco': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'ms_marco_embed': {
        'fields': {},
        's3_path': S3_PATH,
    },
    'workers': {
        'fields': {},
        's3_path': S3_PATH,
    }
}


def _psql_bm25s_tokens_expr(text_sql: str) -> str:
    return (
        'psql_bm25s_tokenize_text('
        f"COALESCE({text_sql}, ''), "
        'true, NULL, false, true'
        ')'
    )


def _check_dataset(dataset):
    if not dataset:
        raise ValueError('`dataset` is required.')


def _get_table_name(dataset):
    _check_dataset(dataset)
    head = ''
    match dataset:
        case 'alpha':
            head = 'ii'
        case 'pd12m':
            head = 'is'
        case (
            'wikipedia_en' | 'wikipedia_en_embed' | 'arxiv'
            | 'arxiv_embed_text' | 'arxiv_embed_abstract'
            | 'arxiv_embed_image' | 'ms_marco' | 'ms_marco_embed'
            | 'medpub' | 'medpub_mesh_headings' | 'arxiv_sections'
            | 'arxiv_embed_section_text' | 'arxiv_embed_abstract_srv'
            | 'arxiv_embed_section_text_srv'
        ):
            head = 'ts'
        case 'workers':
            head = 'sc'
        case _:
            raise ValueError(f'Unsupported dataset (1): {dataset}')
    return f'{head}_{dataset}'


async def _init_schema(dataset):
    table_name = _get_table_name(dataset)
    result = []
    list_sql = []
    match dataset:
        case 'wikipedia_en':
            list_sql = [
                f"""CREATE TABLE IF NOT EXISTS {table_name} (
                    id BIGSERIAL PRIMARY KEY,
                    revid BIGINT NOT NULL,
                    url VARCHAR NOT NULL,
                    title VARCHAR NOT NULL DEFAULT '',
                    origin_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
                    ignored BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""",
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_revid_index '
                    f'ON {table_name} (revid)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_url_index '
                    f'ON {table_name} (url)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_title_index '
                    f'ON {table_name} (title)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_title_index_bm25 '
                    f'ON {table_name} USING psql_bm25s '
                    f'(({_psql_bm25s_tokens_expr("title")}))'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_origin_storage_id_index '
                    f'ON {table_name} (origin_storage_id)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_ignored_index '
                    f'ON {table_name} (ignored)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_created_at_index '
                    f'ON {table_name} (created_at)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_updated_at_index '
                    f'ON {table_name} (updated_at)'
                ),
            ]
            await _init_schema('wikipedia_en_embed')
        case 'wikipedia_en_embed' | 'ms_marco_embed':
            list_sql.extend([
                f"""CREATE TABLE IF NOT EXISTS {table_name} (
                    id BIGSERIAL PRIMARY KEY,
                    title VARCHAR NOT NULL,
                    url VARCHAR NOT NULL,
                    snapshot VARCHAR NOT NULL,
                    source_id BIGINT NOT NULL,
                    chunk_index BIGINT NOT NULL,
                    chunk_text VARCHAR NOT NULL,
                    vector halfvec(768) DEFAULT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""",
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_source_id_index '
                    f'ON {table_name} (source_id)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_chunk_index_index '
                    f'ON {table_name} (chunk_index)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_chunk_text_index '
                    f'ON {table_name} USING psql_bm25s '
                    f'(({_psql_bm25s_tokens_expr("COALESCE(title, '') || ' ' || COALESCE(chunk_text, '')")}))'
                ),
                (
                    f'CREATE UNIQUE INDEX IF NOT EXISTS '
                    f'{table_name}_source_index '
                    f'ON {table_name} (source_id, chunk_index)'
                ),
                f"""CREATE INDEX IF NOT EXISTS {table_name}_vector_index ON
                    {table_name} USING vchordrq (vector halfvec_cosine_ops)
                    WITH (options = $$
                    [build.internal]
                    lists = [20000]
                    build_threads = 6
                    spherical_centroids = true
                $$)""",
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_vector_null_index '
                    f'ON {table_name} (vector) WHERE vector IS NULL'
                ),
                f"SELECT vchordrq_prewarm('{table_name}_vector_index')",
            ])
        case 'medpub':
            list_sql = [
                f"""CREATE TABLE IF NOT EXISTS {table_name} (
                    id BIGSERIAL PRIMARY KEY,
                    title VARCHAR NOT NULL,
                    abstract VARCHAR NOT NULL DEFAULT '',
                    introduction VARCHAR NOT NULL DEFAULT '',
                    conclusion VARCHAR NOT NULL DEFAULT '',
                    journal VARCHAR NOT NULL DEFAULT '',
                    authors JSONB NOT NULL DEFAULT '[]',
                    isbn VARCHAR NOT NULL DEFAULT '',
                    pub_date VARCHAR NOT NULL DEFAULT '',
                    pub_date_year SMALLINT DEFAULT NULL,
                    language VARCHAR NOT NULL DEFAULT '',
                    country VARCHAR NOT NULL DEFAULT '',
                    publication_types JSONB NOT NULL DEFAULT '[]',
                    mesh_headings JSONB NOT NULL DEFAULT '[]',
                    chemicals JSONB NOT NULL DEFAULT '[]',
                    article_ids JSONB NOT NULL DEFAULT '[]',
                    article_ids_flat JSONB DEFAULT NULL,
                    origin_storage_id_txt VARCHAR(1024) NOT NULL DEFAULT '',
                    origin_storage_id_pdf VARCHAR(1024) NOT NULL DEFAULT '',
                    origin_storage_id_tar VARCHAR(1024) NOT NULL DEFAULT '',
                    origin_storage_id_tar_deleted BOOLEAN NOT NULL DEFAULT FALSE,
                    parsed_storage_id_txt VARCHAR(1024) DEFAULT NULL,
                    parsed_storage_id_jats VARCHAR(1024) DEFAULT NULL,
                    parsed_storage_id_pdf VARCHAR(1024) DEFAULT NULL,
                    tags JSONB NOT NULL DEFAULT '{EMPTY_OBJECT}',
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""",
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_title_index '
                    f'ON {table_name} (title)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_abstract_index '
                    f'ON {table_name} USING psql_bm25s '
                    f'(({_psql_bm25s_tokens_expr("abstract")}))'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_journal_index '
                    f'ON {table_name} (journal)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_authors_index '
                    f'ON {table_name} USING gin(authors)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_isbn_index '
                    f'ON {table_name} (isbn)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_pub_date_index '
                    f'ON {table_name} (pub_date)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_pub_date_year_index '
                    f'ON {table_name} (pub_date_year)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_language_index '
                    f'ON {table_name} (language)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_country_index '
                    f'ON {table_name} (country)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_publication_types_index '
                    f'ON {table_name} USING gin(publication_types)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_mesh_headings_index '
                    f'ON {table_name} USING gin(mesh_headings)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_chemicals_index '
                    f'ON {table_name} USING gin(chemicals)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_article_ids_index '
                    f'ON {table_name} USING gin(article_ids)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_article_ids_flat_index '
                    f'ON {table_name} USING gin(article_ids_flat)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_article_ids_flat_index_null '
                    f'ON {table_name} (article_ids_flat) '
                    f'WHERE article_ids_flat IS NULL'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_origin_storage_id_txt_index '
                    f'ON {table_name} (origin_storage_id_txt)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_origin_storage_id_pdf_index '
                    f'ON {table_name} (origin_storage_id_pdf)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_origin_storage_id_tar_index '
                    f'ON {table_name} (origin_storage_id_tar)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_origin_storage_id_tar_deleted_index '
                    f'ON {table_name} (origin_storage_id_tar_deleted)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_parsed_storage_id_txt_index '
                    f'ON {table_name} (parsed_storage_id_txt)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_parsed_storage_id_txt_index_null '
                    f'ON {table_name} (parsed_storage_id_txt) '
                    f'WHERE parsed_storage_id_txt IS NULL'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_parsed_storage_id_jats_index '
                    f'ON {table_name} (parsed_storage_id_jats)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_parsed_storage_id_jats_index_null '
                    f'ON {table_name} (parsed_storage_id_jats) '
                    f'WHERE parsed_storage_id_jats IS NULL'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_parsed_storage_id_pdf_index '
                    f'ON {table_name} (parsed_storage_id_pdf)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_parsed_storage_id_pdf_index_null '
                    f'ON {table_name} (parsed_storage_id_pdf) '
                    f'WHERE parsed_storage_id_pdf IS NULL'
                ),
            ]
        case (
            'arxiv' | 'arxiv_embed_text' | 'arxiv_embed_abstract'
            | 'arxiv_embed_image' | 'arxiv_sections'
            | 'arxiv_embed_section_text' | 'arxiv_embed_abstract_srv'
            | 'arxiv_embed_section_text_srv'
        ):
            list_sql = []
        case 'alpha' | 'pd12m':
            list_sql = [
                f"""CREATE TABLE IF NOT EXISTS {table_name} (
                    id BIGSERIAL PRIMARY KEY,
                    url VARCHAR NOT NULL,
                    hash VARCHAR NOT NULL DEFAULT '',
                    caption VARCHAR NOT NULL DEFAULT '',
                    caption_long VARCHAR NOT NULL DEFAULT '',
                    origin_source VARCHAR NOT NULL DEFAULT '',
                    origin_hash VARCHAR NOT NULL DEFAULT '',
                    origin_width BIGINT NOT NULL DEFAULT 0,
                    origin_height BIGINT NOT NULL DEFAULT 0,
                    origin_storage_id VARCHAR(1024) DEFAULT NULL,
                    processed_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
                    processed_width BIGINT NOT NULL DEFAULT 0,
                    processed_height BIGINT NOT NULL DEFAULT 0,
                    aspect_ratio DOUBLE PRECISION NOT NULL DEFAULT 0,
                    exif JSONB NOT NULL DEFAULT '{EMPTY_OBJECT}',
                    meta JSONB NOT NULL DEFAULT '{EMPTY_OBJECT}',
                    source JSONB NOT NULL DEFAULT '[]',
                    license VARCHAR NOT NULL DEFAULT '',
                    vector halfvec(1152) DEFAULT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""",
                (
                    f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_url_index '
                    f'ON {table_name} (url)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_origin_source_index '
                    f'ON {table_name} (origin_source)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_origin_width_index '
                    f'ON {table_name} (origin_width)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_origin_height_index '
                    f'ON {table_name} (origin_height)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_origin_storage_id_index '
                    f'ON {table_name} (origin_storage_id)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_processed_storage_id_index '
                    f'ON {table_name} (processed_storage_id)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_processed_width_index '
                    f'ON {table_name} (processed_width)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_processed_height_index '
                    f'ON {table_name} (processed_height)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_aspect_ratio_index '
                    f'ON {table_name} (aspect_ratio)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_exif_index '
                    f'ON {table_name} USING gin(exif)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_meta_index '
                    f'ON {table_name} USING gin(meta)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_source_index '
                    f'ON {table_name} USING gin(source)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_created_at_index '
                    f'ON {table_name} (created_at)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_updated_at_index '
                    f'ON {table_name} (updated_at)'
                ),
                f"""CREATE INDEX IF NOT EXISTS {table_name}_vector_index ON
                    {table_name} USING vchordrq (vector halfvec_l2_ops)
                    WITH (options = $$
                    residual_quantization = true
                    [build.internal]
                    lists = [20000]
                    build_threads = 6
                    spherical_centroids = false
                $$)""",
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_caption_index '
                    f"ON {table_name} (caption) WHERE caption = ''"
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_caption_long_index '
                    f"ON {table_name} (caption_long) "
                    f"WHERE caption_long = ''"
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_vector_null_index '
                    f'ON {table_name} (vector) WHERE vector IS NULL'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS {table_name}_license_index '
                    f'ON {table_name} (license)'
                ),
                f"SELECT vchordrq_prewarm('{table_name}_vector_index')",
            ]
        case 'workers':
            list_sql = [
                f"""CREATE TABLE IF NOT EXISTS {table_name} (
                    id BIGSERIAL PRIMARY KEY,
                    uuid VARCHAR NOT NULL,
                    workflow VARCHAR NOT NULL,
                    last_heartbeat TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""",
                (
                    f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_uuid_index '
                    f'ON {table_name} (uuid)'
                ),
                (
                    f'CREATE INDEX IF NOT EXISTS '
                    f'{table_name}_last_heartbeat_index '
                    f'ON {table_name} (last_heartbeat)'
                ),
            ]
        case _:
            raise ValueError(f'Unsupported dataset (2): {dataset}')

    for sql in list_sql:
        res = await execute(sql)
        result.append(res)
        if GlobalConfig.DEBUG:
            logger.info('Init: %s', sql)
    return result


def _enrich_data(data):
    data = data.copy()
    if data.get('exif') is not None and data['exif'] != '':
        data['exif'] = Jsonb(data['exif'])
    if data.get('meta') is not None and data['meta'] != '':
        data['meta'] = Jsonb(data['meta'])
    if data.get('source') is not None and data['source'] != '':
        data['source'] = Jsonb(data['source'])
    if data.get('categories') is not None and data['categories'] != '':
        data['categories'] = Jsonb(data['categories'])
    if data.get('versions') is not None and data['versions'] != '':
        data['versions'] = Jsonb(data['versions'])
    if data.get('authors') is not None and data['authors'] != '':
        data['authors'] = Jsonb(data['authors'])
    if data.get('submitter') is not None and data['submitter'] != '':
        data['submitter'] = Jsonb(data['submitter'])
    if data.get('updated_at') is None:
        data['updated_at'] = datetime.datetime.now()
    return data


async def _insert_rows(dataset, data, deplicate_ignore=None, tail=''):
    table_name = _get_table_name(dataset)
    if not data:
        raise ValueError('`data` is required.')
    if not isinstance(data, list):
        data = [data]
    deplicate_ignore = deplicate_ignore or []
    list_sql = []
    if deplicate_ignore:
        tail = (
            f" ON CONFLICT ({', '.join(deplicate_ignore)}) "
            f'DO NOTHING {tail}'
        )
    for row in data:
        items = list(_enrich_data(row).items())
        columns = ', '.join(key for key, _ in items)
        placeholders = ', '.join(['%s'] * len(items))
        values = tuple(value for _, value in items)
        list_sql.append([
            f'INSERT INTO {table_name} ({columns}) VALUES '
            f'({placeholders}) {tail}',
            values,
        ])
    result = []
    for sql, values in list_sql:
        result.append(await query(sql, values))
    return result


async def _url_exists(dataset, url):
    table_name = _get_table_name(dataset)
    result = await query(
        f'SELECT url FROM {table_name} WHERE url = %s',
        (url,),
    )
    return len(result) > 0


def _snapshot(meta):
    if meta.get('processed_storage_id'):
        return get_url_by_key(meta.get('processed_storage_id'))
    if meta.get('origin_storage_id'):
        return get_url_by_key(meta.get('origin_storage_id'))
    if meta.get('url'):
        return meta.get('url')
    if meta.get('id') is not None:
        return meta.get('id')
    raise ValueError('No valid identifier found.')


async def _update_rows_by_id(
    dataset,
    item_id,
    data,
    deplicate_ignore=None,
    tail='',
):
    table_name = _get_table_name(dataset)
    if not item_id:
        raise ValueError('`id` is required.')
    if not data:
        raise ValueError('`data` is required.')
    deplicate_ignore = deplicate_ignore or []
    if isinstance(item_id, list) and isinstance(data, list):
        if len(item_id) != len(data):
            raise ValueError('`id` and `data` must have the same length.')
    elif not isinstance(item_id, list) and not isinstance(data, list):
        item_id = [item_id]
        data = [data]
    else:
        raise ValueError('`id` and `data` must have the same length.')
    list_sql = []
    result = []
    for current_id, row in zip(item_id, data):
        items = list(_enrich_data(row).items())
        columns = ', '.join(key for key, _ in items)
        placeholders = ', '.join(['%s'] * len(items))
        values = tuple(value for _, value in items)
        list_sql.append([
            f'UPDATE {table_name} SET ({columns}) = ({placeholders}) '
            f'WHERE id = %s {tail}',
            values + (current_id,),
        ])
    for sql, values in list_sql:
        resp = None
        err = None
        try:
            resp = await query(sql, values)
        except UniqueViolation as exc:
            err = exc
            if deplicate_ignore:
                logger.exception(exc)
            else:
                raise
        result.append(resp or err)
    return result


def _build_dataset(dataset):
    _check_dataset(dataset)
    ds = Empty()

    async def init_instant():
        return await _init_schema(dataset)

    def get_table_name_instant():
        return _get_table_name(dataset)

    async def url_exists_instant(url):
        return await _url_exists(dataset, url)

    async def insert_instant(data, deplicate_ignore=None, tail=''):
        return await _insert_rows(
            dataset,
            data,
            deplicate_ignore=deplicate_ignore,
            tail=tail,
        )

    async def update_by_id_instant(
        item_id,
        data,
        deplicate_ignore=None,
        tail='',
    ):
        return await _update_rows_by_id(
            dataset,
            item_id,
            data,
            deplicate_ignore=deplicate_ignore,
            tail=tail,
        )

    async def execute_instant(sql, values=None, **kwargs):
        return await execute(sql, values, **kwargs)

    async def query_instant(sql, values=None, **kwargs):
        return await query(sql, values, **kwargs)

    async def exists(meta):
        return await url_exists_instant(meta['url'])

    ds.execute = execute_instant
    ds.init = init_instant
    ds.exists = exists
    ds.get_table_name = get_table_name_instant
    ds.insert = insert_instant
    ds.query = query_instant
    ds.snapshot = _snapshot
    ds.update_by_id = update_by_id_instant
    ds.url_exists = url_exists_instant
    return ds


def map_field(set_name, meta, field, i2d=False, default=None):
    return meta.get((
        I2D_JSON if i2d else RULES[set_name]
    ).get(field, field)) or default


async def init(name, i2d=False):
    if name is None:
        raise Exception('Dataset name is required.')
    if RULES.get(name) is None:
        raise Exception(f'Unsupported dataset (3): {name}')
    if RULES[name].get('fields') is None and not i2d:
        raise Exception(
            f'Only `img2dataset` mode is supported for this dataset: {name}'
        )
    name = name.lower()
    dataset = _build_dataset(name)
    await dataset.init()

    def get_s3_key(meta):
        if i2d:
            raise Exception(
                'This function is not supported when using `img2dataset` mode.'
            )
        subfix = 'jpg'
        match name:
            case 'wikipedia_en':
                subfix = 'json'
            case 'arxiv':
                subfix = 'pdf'
        return os.path.join(
            RULES[name].get('s3_path', S3_PATH),
            f"{meta['hash'] if meta.get('hash') else sha256(meta['url'])}.{subfix}"
        )

    def get_s3_key_i2d(origin_meta):
        if not i2d:
            raise Exception(
                'This function is only supported when using `img2dataset` mode.'
            )
        return os.path.join(
            RULES[name].get('s3_path', S3_PATH),
            origin_meta['key'][:5], f"{origin_meta['key']}.jpg"
        )

    def map_meta(meta):

        def mf(field, default=None):
            return map_field(name, meta, field, i2d, default)

        url = mf('url')
        if url is None or url == '':
            raise ValueError('URL is required.')
        width, height, ratio, hash = 0, 0, 0, sha256(url)
        origin_storage_id = get_address_by_key(
            get_s3_key_i2d(meta) if i2d else get_s3_key({'hash': hash})
        )
        try:
            width, height = int(meta.get('width')), int(meta.get('height'))
            ratio = width / height if height != 0 else 0
        except Exception as e:
            pass
        return {
            'url': url,
            'caption': mf('caption', ''),
            'caption_long': mf('caption_long', ''),
            'hash': hash,
            'vector': None,
            'origin_source': mf('source', ''),
            'origin_hash': mf('origin_hash', ''),
            'origin_width': width,
            'origin_height': height,
            'origin_storage_id': origin_storage_id,
            'processed_storage_id': '',
            'processed_width': 0,
            'processed_height': 0,
            'aspect_ratio': ratio,
            'exif': {} if mf('exif') is None else json.loads(mf('exif')),
            'meta': mf('meta', {}),
            'source': name,
            'license': mf('license', ''),
        }

    dataset.name = name
    dataset.map_meta = RULES[name]['fields'] \
        if RULES[name].get('fields').__class__.__name__ == 'function' \
        else map_meta
    dataset.get_s3_key = get_s3_key
    dataset.get_s3_key_i2d = get_s3_key_i2d
    return dataset


async def get_datasets():
    SQL = """SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'public'
        AND table_type = 'BASE TABLE'
        ORDER BY table_name"""
    resp = await query(SQL)
    return sorted([table['table_name'][3:] for table in resp])


async def count(sql):
    return (await query(sql))[0]['count']


def get_ratio(a, b, format=True):
    result = a / b if b != 0 else 0
    return f'{round(result * 100, 2)}%' if format else result


async def analyze(ds):
    SQL_COUNT = f'SELECT count(id) FROM {ds.get_table_name()}'
    SQL_PROCESSED_FULL = f'{SQL_COUNT} WHERE {SQL_PROCESSED}'
    result = {}
    result['fetched'] = await count(SQL_COUNT)
    result['valid'] = await count(SQL_PROCESSED_FULL)
    result['valid_ratio'] = get_ratio(result['valid'], result['fetched'])
    result['reprocessed'] = await count(
        SQL_PROCESSED_FULL
        + " AND processed_storage_id SIMILAR TO '%processed\\.jpg'"
    )
    result['reprocessed_ratio'] = get_ratio(
        result['reprocessed'], result['valid']
    )
    result['unique'] = await count(f'{SQL_PROCESSED_FULL} AND similar_to = 0')
    result['unique_ratio'] = get_ratio(result['unique'], result['valid'])
    result['duplicated'] = await count(f'{SQL_PROCESSED_FULL} AND similar_to != 0')
    result['duplicated_ratio'] = get_ratio(
        result['duplicated'], result['valid']
    )
    result['overall_availability'] = get_ratio(
        result['unique'], result['fetched']
    )
    return result


__all__ = [
    'SQL_PROCESSED',
    'analyze',
    'get_datasets',
    'init',
]
