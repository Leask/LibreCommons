import asyncio
import datetime
import json
import os
import random
from typing import List

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from lib import logger
from lib.env import DIMENSION, GlobalConfig, load_root_env
from lib.retrieval.db import (
    SUB_QUERY_COUNT,
    clean_db_async,
    execute_query_async,
    get_pool_async,
    init_db,
    query_db_async,
)
from lib.s3 import get_url_by_key
from lib.utilitas import Empty


load_root_env()


def _env_flag(*names: str, default: str = 'false') -> bool:
    for name in names:
        value = os.getenv(name)
        if value is not None:
            return value.lower() == 'true'
    return default.lower() == 'true'


DEBUG = _env_flag('DEBUG')
VACUUM_CHANCE = 100000
EMPTY_OBJECT = '{}'

_extensions_ensured = False
_EXTENSION_LOCK = asyncio.Lock()

get_pool = get_pool_async
init_pool = get_pool_async
clean_db = clean_db_async
execute_query = execute_query_async
query_db = query_db_async


async def ensure_extensions() -> None:
    global _extensions_ensured
    if _extensions_ensured:
        return
    async with _EXTENSION_LOCK:
        if _extensions_ensured:
            return
        await init_db()
        sqls = [
            'CREATE EXTENSION IF NOT EXISTS vchord CASCADE',
            'CREATE EXTENSION IF NOT EXISTS psql_bm25s',
            'SET vchordrq.probes = 100',
        ]
        for sql in sqls:
            await execute_query_async(sql, access_mode='primary')
            if GlobalConfig.DEBUG:
                logger.info('Init: %s', sql)
        _extensions_ensured = True


async def execute(
    sql,
    values=None,
    log=False,
    autocommit=True,
    batch=False,
):
    del autocommit
    await ensure_extensions()
    if log or DEBUG:
        render_value = f' w/ {values}' if values else ''
        logger.info(f'Executing: {sql}{render_value}')
    if batch:
        results = []
        for value in values or []:
            results.append(
                await execute_query_async(sql, value, access_mode='primary')
            )
        return results
    return await execute_query_async(sql, values, access_mode='primary')


async def query(sql=None, values=None, **kwargs):
    return await execute(sql, values, **kwargs)


async def batch_insert(sql=None, values=None, **kwargs):
    return await execute(sql, values, batch=True, **kwargs)


def psql_bm25s_tokens_expr(text_sql: str) -> str:
    return (
        'psql_bm25s_tokenize_text('
        f"COALESCE({text_sql}, ''), "
        'true, NULL, false, true'
        ')'
    )


def check_dataset(dataset):
    if not dataset:
        raise ValueError('`dataset` is required.')


async def vacuum_table(table_name, force=False):
    if force or random.randint(1, VACUUM_CHANCE) == 1:
        return await execute(f'VACUUM {table_name}', log=True)


def get_table_name(dataset):
    check_dataset(dataset)
    head, tail = '', ''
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
    table_name = f'{head}_{dataset}' + (f'_{tail}' if tail else '')
    return table_name


async def truncate(dataset, force=False):
    assert force, 'Make sure you know what you are doing!'
    table_name = get_table_name(dataset)
    return await execute(f'TRUNCATE {table_name}', log=True)


def generate_empty_vector(dim=DIMENSION):
    return f"'{','.join(['0'] * dim)}'::vector"


async def init(dataset):
    table_name = get_table_name(dataset)
    result, list_sql = [], []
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
                    f'(({psql_bm25s_tokens_expr("title")}))'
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
            await init('wikipedia_en_embed')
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
                    f'(({psql_bm25s_tokens_expr("COALESCE(title, '') || ' ' || COALESCE(chunk_text, '')")}))'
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
                    f'(({psql_bm25s_tokens_expr("abstract")}))'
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


def enrich_data(data):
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


async def insert(dataset, data, deplicate_ignore=[], tail=''):
    table_name = get_table_name(dataset)
    if not data:
        raise ValueError('`data` is required.')
    if type(data) is not list:
        data = [data]
    list_sql = []
    if deplicate_ignore:
        tail = f" ON CONFLICT ({', '.join(deplicate_ignore)}) DO NOTHING {tail}"
    for d in data:
        items = list(enrich_data(d).items())
        columns = ', '.join(key for key, _ in items)
        placeholders = ', '.join(['%s'] * len(items))
        values = tuple(value for _, value in items)
        list_sql.append([
            f'INSERT INTO {table_name} ({columns}) VALUES ({placeholders}) {tail}',
            values,
        ])
    result = []
    for sql in list_sql:
        result.append(await query(sql[0], sql[1]))
    return result


async def url_exists(dataset, url):
    table_name = get_table_name(dataset)
    result = await query(
        f'SELECT url FROM {table_name} WHERE url = %s',
        (url,),
    )
    return len(result) > 0


def snapshot(meta):
    if meta.get('processed_storage_id'):
        return get_url_by_key(meta.get('processed_storage_id'))
    if meta.get('origin_storage_id'):
        return get_url_by_key(meta.get('origin_storage_id'))
    if meta.get('url'):
        return meta.get('url')
    if meta.get('id') is not None:
        return meta.get('id')
    raise ValueError('No valid identifier found.')


async def update_by_id(dataset, id, data, deplicate_ignore=[], tail=''):
    table_name = get_table_name(dataset)
    if not id:
        raise ValueError('`id` is required.')
    if not data:
        raise ValueError('`data` is required.')
    if type(id) is list and type(data) is list:
        if len(id) != len(data):
            raise ValueError('`id` and `data` must have the same length.')
    elif type(id) is not list and type(data) is not list:
        id = [id]
        data = [data]
    else:
        raise ValueError('`id` and `data` must have the same length.')
    list_sql = []
    result = []
    for i, d in zip(id, data):
        items = list(enrich_data(d).items())
        columns = ', '.join(key for key, _ in items)
        placeholders = ', '.join(['%s'] * len(items))
        values = tuple(value for _, value in items)
        list_sql.append([
            f'UPDATE {table_name} SET ({columns}) = ({placeholders}) '
            f'WHERE id = %s {tail}',
            values + (i,),
        ])
    for sql in list_sql:
        resp, err = None, None
        try:
            resp = await query(sql[0], sql[1])
        except UniqueViolation as e:
            err = e
            if deplicate_ignore:
                logger.exception(e)
            else:
                raise e
        result.append(resp or err)
    return result


def get_dataset(dataset):
    check_dataset(dataset)
    ds = Empty()

    async def init_instant():
        return await init(dataset)

    def get_table_name_instant():
        return get_table_name(dataset)

    async def url_exists_instant(url):
        return await url_exists(dataset, url)

    async def insert_instant(data, deplicate_ignore=[], tail=''):
        return await insert(
            dataset,
            data,
            deplicate_ignore=deplicate_ignore,
            tail=tail,
        )

    async def update_by_id_instant(id, data, deplicate_ignore=[], tail=''):
        return await update_by_id(
            dataset,
            id,
            data,
            deplicate_ignore=deplicate_ignore,
            tail=tail,
        )

    async def execute_instant(sql, values=None, **kwargs):
        return await execute(sql, values, **kwargs)

    async def query_instant(sql, values=None, **kwargs):
        return await query(sql, values, **kwargs)

    async def truncate_instant(force=False):
        return await truncate(dataset, force=force)

    async def exists(meta):
        return await url_exists_instant(meta['url'])

    ds.execute = execute_instant
    ds.init = init_instant
    ds.exists = exists
    ds.get_table_name = get_table_name_instant
    ds.insert = insert_instant
    ds.truncate = truncate_instant
    ds.query = query_instant
    ds.snapshot = snapshot
    ds.update_by_id = update_by_id_instant
    ds.url_exists = url_exists_instant
    return ds


__all__ = [
    'SUB_QUERY_COUNT',
    'EMPTY_OBJECT',
    'psql_bm25s_tokens_expr',
    'get_pool',
    'init_pool',
    'clean_db',
    'execute_query',
    'query_db',
    'execute',
    'query',
    'batch_insert',
    'check_dataset',
    'vacuum_table',
    'get_table_name',
    'truncate',
    'generate_empty_vector',
    'init',
    'enrich_data',
    'insert',
    'url_exists',
    'snapshot',
    'update_by_id',
    'get_dataset',
]
