from lib.config import GlobalConfig, DIMENSION
from lib.utilitas import Empty
from lib.s3 import get_url_by_key
from lib import logger
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool
from psycopg.types.json import Jsonb
from psycopg.errors import UniqueViolation
import datetime
import os
import random
import time
from dataclasses import dataclass
from typing import Any, Optional


POSTGRES_HOST = os.getenv('POSTGRES_HOST')
POSTGRES_PORT = os.getenv('POSTGRES_PORT')
POSTGRES_USER = os.getenv('POSTGRES_USER')
POSTGRES_PASSWORD = os.getenv('POSTGRES_PASSWORD')
POSTGRES_DB = os.getenv('POSTGRES_DB')

DEBUG = os.getenv('DEBUG', 'false').lower() == 'true'
VACUUM_CHANCE = 100000
EMPTY_OBJECT = '{}'
pool = None
_extensions_ensured = False


@dataclass
class BufferedResult:
    rows: list[Any]
    description: Optional[Any]
    rowcount: Optional[int]
    statusmessage: str
    _index: int = 0

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        if self._index >= len(self.rows):
            return None
        row = self.rows[self._index]
        self._index += 1
        return row


def configure(conn):
    register_vector(conn)
    config_extensions(conn)


def init_pool():
    global pool, _extensions_ensured
    if pool is None:
        pool = ConnectionPool(
            conninfo=f'postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}',
            open=True,
            configure=configure,
            min_size=int(os.getenv('POSTGRES_POOL_MIN_SIZE', '3')),
            max_size=int(os.getenv('POSTGRES_POOL_MAX_SIZE', '32')),
        )
    if not _extensions_ensured:
        ensure_extensions()
        _extensions_ensured = True
    return pool


def execute(sql, values=None, log=False, autocommit=True, batch=False):
    init_pool()
    with pool.connection() as conn:
        if log or DEBUG:
            render_value = f' w/ {values}' if values else ''
            logger.info(f'Executing: {sql}{render_value}')
        str_time = time.time()
        if batch:
            conn.autocommit = False
            cursor = None
            for value in values:
                conn.execute(sql, value)
            rows = []
            description = None
            rowcount = None
            statusmessage = ''
        else:
            conn.autocommit = autocommit
            cursor = conn.execute(sql, values)
            description = cursor.description
            rows = cursor.fetchall() if description else []
            rowcount = cursor.rowcount
            statusmessage = cursor.statusmessage
        if not conn.autocommit:
            conn.commit()
        end_time = time.time()
        if log or DEBUG:
            logger.info(
                f'>>> Execution time: {end_time - str_time:.2f} seconds.')
        return BufferedResult(
            rows=rows,
            description=description,
            rowcount=rowcount,
            statusmessage=statusmessage,
        )


def config_extensions(conn):
    sqls = ['SET vchordrq.probes = 100']
    conn.autocommit = True
    with conn.cursor() as cur:
        for sql in sqls:
            cur.execute(sql)
            if GlobalConfig.DEBUG:
                logger.info(f'Init: {sql} => {cur.statusmessage}')


def ensure_extensions():
    # https://docs.vectorchord.ai/vectorchord/getting-started/overview.html
    sqls = [
        'CREATE EXTENSION IF NOT EXISTS vchord CASCADE',
        'CREATE EXTENSION IF NOT EXISTS pg_search'
    ]
    with pool.connection() as conn:
        conn.autocommit = True
        for sql in sqls:
            conn.execute(sql)
            if GlobalConfig.DEBUG:
                logger.info(f'Init: {sql} => {conn.statusmessage}')


def check_dataset(dataset):
    if not dataset:
        raise ValueError('`dataset` is required.')


def vacuum_table(table_name, force=False):
    if force or random.randint(1, VACUUM_CHANCE) == 1:
        return execute(f'VACUUM {table_name}', log=True)


def get_table_name(dataset):
    check_dataset(dataset)
    head, tail = '', ''
    match dataset:
        case 'alpha':
            head = 'ii'
        case 'pd12m':
            head = 'is'
        case 'wikipedia_en' | 'wikipedia_en_embed' | 'arxiv' | \
            'arxiv_embed_text' | 'arxiv_embed_abstract' | \
            'arxiv_embed_image' | 'ms_marco' | 'ms_marco_embed' | 'medpub' | \
            'medpub_mesh_headings' | 'arxiv_sections' | \
            'arxiv_embed_section_text' | 'arxiv_embed_abstract_srv' | \
                'arxiv_embed_section_text_srv':
            head = 'ts'
        case 'workers':
            head = 'sc'
        case _:
            raise ValueError(f'Unsupported dataset (1): {dataset}')
    table_name = f'{head}_{dataset}' + (f'_{tail}' if tail else '')
    # todo: disabled for now by @Leask for speed up
    # vacuum_table(table_name)
    return table_name


def truncate(dataset, force=False):
    assert force, 'Make sure you know what you are doing!'
    table_name = get_table_name(dataset)
    return execute(f'TRUNCATE {table_name}', log=True)


def generate_empty_vector(dim=DIMENSION):
    return f"'{','.join(['0'] * dim)}'::vector"


def init(dataset):
    table_name = get_table_name(dataset)
    result, list_sql = [], []
    match dataset:
        # wikiextractor enwiki-20250201-pages-articles-multistream.xml - -json - o wiki_ext - -no-templates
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
                f'CREATE INDEX IF NOT EXISTS {table_name}_revid_index ON {table_name} (revid)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_url_index ON {table_name} (url)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_title_index ON {table_name} (title)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_title_index_bm25 ON {table_name} USING bm25 (id, title) WITH (key_field="id")',
                f'CREATE INDEX IF NOT EXISTS {table_name}_origin_storage_id_index ON {table_name} (origin_storage_id)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_ignored_index ON {table_name} (ignored)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_created_at_index ON {table_name} (created_at)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_updated_at_index ON {table_name} (updated_at)',
            ]
            init('wikipedia_en_embed')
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
                f'CREATE INDEX IF NOT EXISTS {table_name}_source_id_index ON {table_name} (source_id)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_chunk_index_index ON {table_name} (chunk_index)',
                f"CREATE INDEX IF NOT EXISTS {table_name}_chunk_text_index ON {table_name} USING bm25 (id, title, chunk_text) WITH (key_field='id')",
                f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_source_index ON {table_name} (source_id, chunk_index)',
                f"""CREATE INDEX IF NOT EXISTS {table_name}_vector_index ON {table_name} USING vchordrq (vector halfvec_cosine_ops) WITH (options = $$
                    [build.internal]
                    lists = [20000]
                    build_threads = 6
                    spherical_centroids = true
                $$)""",
                f'CREATE INDEX IF NOT EXISTS {table_name}_vector_null_index ON {table_name} (vector) WHERE vector IS NULL',
                f"SELECT vchordrq_prewarm('{table_name}_vector_index')"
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
                f'CREATE INDEX IF NOT EXISTS {table_name}_title_index ON {table_name} (title)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_abstract_index ON {table_name} USING bm25 (id, abstract) WITH (key_field="id")',
                f'CREATE INDEX IF NOT EXISTS {table_name}_journal_index ON {table_name} (journal)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_authors_index ON {table_name} USING gin(authors)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_isbn_index ON {table_name} (isbn)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_pub_date_index ON {table_name} (pub_date)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_pub_date_year_index ON {table_name} (pub_date_year)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_language_index ON {table_name} (language)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_country_index ON {table_name} (country)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_publication_types_index ON {table_name} USING gin(publication_types)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_mesh_headings_index ON {table_name} USING gin(mesh_headings)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_chemicals_index ON {table_name} USING gin(chemicals)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_article_ids_index ON {table_name} USING gin(article_ids)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_article_ids_flat_index ON {table_name} USING gin(article_ids_flat)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_article_ids_flat_index_null ON {table_name} (article_ids_flat) WHERE article_ids_flat IS NULL',
                f'CREATE INDEX IF NOT EXISTS {table_name}_origin_storage_id_txt_index ON {table_name} (origin_storage_id_txt)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_origin_storage_id_pdf_index ON {table_name} (origin_storage_id_pdf)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_origin_storage_id_tar_index ON {table_name} (origin_storage_id_tar)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_origin_storage_id_tar_deleted_index ON {table_name} (origin_storage_id_tar_deleted)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_parsed_storage_id_txt_index ON {table_name} (parsed_storage_id_txt)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_parsed_storage_id_txt_index_null ON {table_name} (parsed_storage_id_txt) WHERE parsed_storage_id_txt IS NULL',
                f'CREATE INDEX IF NOT EXISTS {table_name}_parsed_storage_id_jats_index ON {table_name} (parsed_storage_id_jats)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_parsed_storage_id_jats_index_null ON {table_name} (parsed_storage_id_jats) WHERE parsed_storage_id_jats IS NULL',
                f'CREATE INDEX IF NOT EXISTS {table_name}_parsed_storage_id_pdf_index ON {table_name} (parsed_storage_id_pdf)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_parsed_storage_id_pdf_index_null ON {table_name} (parsed_storage_id_pdf) WHERE parsed_storage_id_pdf IS NULL',
                f'CREATE INDEX IF NOT EXISTS {table_name}_tags_index ON {table_name} USING gin(tags)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_created_at_index ON {table_name} (created_at)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_updated_at_index ON {table_name} (updated_at)',
                f"""CREATE INDEX IF NOT EXISTS {table_name}_unprocessed_article_ids_index ON {table_name} (id)
                WHERE (jsonb_array_length(article_ids) > 0
                OR jsonb_array_length(mesh_headings) > 0)
                AND article_ids_flat IS NULL"""
            ]
        case 'medpub_mesh_headings':
            list_sql = [
                f"""CREATE TABLE IF NOT EXISTS {table_name} (
                    id BIGSERIAL PRIMARY KEY,
                    article_id BIGINT NOT NULL,
                    DescriptorName VARCHAR NOT NULL,
                    DescriptorUI VARCHAR NOT NULL,
                    DescriptorMajor BOOLEAN NOT NULL,
                    QualifierName VARCHAR DEFAULT NULL,
                    QualifierUI VARCHAR DEFAULT NULL,
                    QualifierMajor BOOLEAN DEFAULT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""",
                f'CREATE INDEX IF NOT EXISTS {table_name}_article_id_index ON {table_name} (article_id)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_DescriptorName_index ON {table_name} (DescriptorName)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_DescriptorUI_index ON {table_name} (DescriptorUI)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_DescriptorMajor_index ON {table_name} (DescriptorMajor)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_QualifierName_index ON {table_name} (QualifierName)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_QualifierUI_index ON {table_name} (QualifierUI)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_QualifierMajor_index ON {table_name} (QualifierMajor)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_created_at_index ON {table_name} (created_at)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_updated_at_index ON {table_name} (updated_at)',
                f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_mesh_headings_unique ON {table_name} (article_id, DescriptorName, DescriptorUI, DescriptorMajor, QualifierName, QualifierUI, QualifierMajor)',
            ]
        case 'arxiv' | 'arxiv_embed_text' | 'arxiv_embed_abstract' \
            | 'arxiv_embed_image' | 'arxiv_sections' \
            | 'arxiv_embed_section_text' | 'arxiv_embed_abstract_srv' \
                | 'arxiv_embed_section_text_srv':
            list_sql = [
                # todo: disabled temporary by @Leask
                # we need to tidy up the table structure
                # f"""CREATE TABLE IF NOT EXISTS {table_name} (
                #     id BIGSERIAL PRIMARY KEY,
                #     paper_id VARCHAR NOT NULL, -- id
                #     submitter JSONB NOT NULL DEFAULT '[]',
                #     authors JSONB NOT NULL DEFAULT '[]',
                #     title VARCHAR NOT NULL,
                #     comments VARCHAR NOT NULL DEFAULT '',
                #     journal_ref VARCHAR NOT NULL DEFAULT '', -- journal-ref
                #     doi VARCHAR NOT NULL DEFAULT '',
                #     report_no VARCHAR NOT NULL DEFAULT '', -- report-no
                #     categories JSONB NOT NULL DEFAULT '[]',
                #     versions JSONB NOT NULL DEFAULT '[]',
                #     hash VARCHAR NOT NULL, --abstract_md5
                #     license VARCHAR NOT NULL DEFAULT '',
                #     abstract VARCHAR NOT NULL DEFAULT '',
                #     url VARCHAR NOT NULL,
                #     origin_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
                #     created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                #     updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                # )""",
                # alter table  ts_arxiv add column pub_date_year_month INTEGER default null;
                # f'CREATE INDEX IF NOT EXISTS ts_arxiv_pub_date_year_month ON ts_arxiv (pub_date_year_month)',
                # f'CREATE INDEX IF NOT EXISTS ts_arxiv_pub_date_year_month_null_index ON ts_arxiv (pub_date_year_month) WHERE pub_date_year_month IS NULL'
                # f'CREATE INDEX IF NOT EXISTS ts_arxiv_title_abstract_index_bm25 ON ts_arxiv USING bm25 (id, title, abstract) WITH (key_field="id")',
                # new table for title bm25 index
                # f'CREATE TABLE IF NOT EXISTS ts_arxiv_title (id BIGSERIAL PRIMARY KEY, title VARCHAR NOT NULL)',
                # f'INSERT INTO ts_arxiv_title (id, title) SELECT id, title FROM ts_arxiv',
                # f'CREATE INDEX IF NOT EXISTS ts_arxiv_title_index_bm25 ON ts_arxiv_title USING bm25 (id, title) WITH (key_field="id")',

                # f'CREATE INDEX IF NOT EXISTS {table_name}_authors_index ON {table_name} USING gin(authors)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_categories_index ON {table_name} USING gin(categories)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_comments_index ON {table_name} USING gin(comments)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_created_at_index ON {table_name} (created_at)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_doi_index ON {table_name} (doi)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_journal_ref_index ON {table_name} (journal_ref)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_license_index ON {table_name} (license)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_origin_storage_id_index ON {table_name} (origin_storage_id)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_report_no_index ON {table_name} (report_no)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_submitter_index ON {table_name} USING gin(submitter)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_title_index ON {table_name} USING gin(title)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_updated_at_index ON {table_name} (updated_at)',
                # f'CREATE INDEX IF NOT EXISTS {table_name}_versions_index ON {table_name} USING gin(versions)',
                # f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_hash_index ON {table_name} (hash)',
                # f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_paper_id_index ON {table_name} (paper_id)',
                # f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_url_index ON {table_name} (url)',
                # f'CREATE INDEX IF NOT EXISTS ts_arxiv_sections_introduction_text_index_bm25 ON ts_arxiv_sections USING bm25 (id, introduction_text) WITH (key_field="id")',
                # patch for arxiv dataset
                # f'ALTER TABLE ts_arxiv ADD COLUMN validated BOOLEAN NOT NULL DEFAULT FALSE;',
                # f'CREATE INDEX IF NOT EXISTS ts_arxiv_validated_index ON ts_arxiv (validated);',
                # CREATE INDEX IF NOT EXISTS ts_arxiv_embed_section_text_srv_vector_index ON ts_arxiv_embed_section_text_srv USING vchordrq (introduction_vector halfvec_l2_ops)  WITH (options = $$
                #     residual_quantization = true
                #     [build.internal]
                #     lists = [6500]
                #     build_threads = 4
                #     spherical_centroids = false
                # $$);
                # CREATE INDEX IF NOT EXISTS ts_arxiv_embed_abstract_srv_vector_index ON ts_arxiv_embed_abstract_srv USING vchordrq (vector halfvec_l2_ops)  WITH (options = $$
                #     residual_quantization = true
                #     [build.internal]
                #     lists = [6500]
                #     build_threads = 4
                #     spherical_centroids = false
                # $$);
                # alter table ts_arxiv add column summary TEXT DEFAULT NULL;
                # create index ts_arxiv_summary_index on ts_arxiv (summary) WHERE summary IS NULL;
                # ALTER TABLE ts_arxiv ADD COLUMN organizations TEXT DEFAULT NULL;
                # CREATE INDEX IF NOT EXISTS ts_arxiv_organizations_index ON ts_arxiv (organizations) WHERE organizations IS NULL;
                # CREATE INDEX IF NOT EXISTS ts_arxiv_organizations_index_text ON ts_arxiv (organizations);
                # CREATE INDEX IF NOT EXISTS ts_medpub_journal ON ts_medpub (journal);
                # f'CREATE INDEX IF NOT EXISTS ts_pubmed_article_body_sections_article_id ON pubmed.ts_pubmed_article_body_sections (article_id)',
                # f'CREATE INDEX IF NOT EXISTS ts_pubmed_article_body_sections_sec_class_index_null ON pubmed.ts_pubmed_article_body_sections (sec_class) WHERE sec_class IS NULL',
                # ALTER TABLE ts_arxiv ADD COLUMN ready BOOLEAN NOT NULL DEFAULT FALSE
                # CREATE INDEX idx_ts_arxiv_ready ON ts_arxiv(ready)
                # update ts_arxiv set ready = true
                # ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN ready BOOLEAN NOT NULL DEFAULT FALSE
                # UPDATE pubmed.ts_pubmed_articles set ready = true
                # CREATE INDEX idx_ts_pubmed_articles_ready ON pubmed.ts_pubmed_articles(ready)
                # alter table pubmed.ts_pubmed_articles add column original_tar_storage_id text default null
                # CREATE INDEX idx_ts_pubmed_articles_original_tar_storage_id ON pubmed.ts_pubmed_articles(original_tar_storage_id)
                # CREATE INDEX idx_ts_pubmed_articles_original_tar_storage_id_null ON pubmed.ts_pubmed_articles(original_tar_storage_id) WHERE original_tar_storage_id IS NULL
            ]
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
                f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_url_index ON {table_name} (url)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_origin_source_index ON {table_name} (origin_source)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_origin_width_index ON {table_name} (origin_width)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_origin_height_index ON {table_name} (origin_height)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_origin_storage_id_index ON {table_name} (origin_storage_id)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_processed_storage_id_index ON {table_name} (processed_storage_id)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_processed_width_index ON {table_name} (processed_width)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_processed_height_index ON {table_name} (processed_height)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_aspect_ratio_index ON {table_name} (aspect_ratio)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_exif_index ON {table_name} USING gin(exif)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_meta_index ON {table_name} USING gin(meta)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_source_index ON {table_name} USING gin(source)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_created_at_index ON {table_name} (created_at)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_updated_at_index ON {table_name} (updated_at)',
                f"""CREATE INDEX IF NOT EXISTS {table_name}_vector_index ON {table_name} USING vchordrq (vector halfvec_l2_ops)  WITH (options = $$
                    residual_quantization = true
                    [build.internal]
                    lists = [20000]
                    build_threads = 6
                    spherical_centroids = false
                $$)""",
                f"CREATE INDEX IF NOT EXISTS {table_name}_caption_index ON {table_name} (caption) WHERE caption = ''",
                f"CREATE INDEX IF NOT EXISTS {table_name}_caption_long_index ON {table_name} (caption_long) WHERE caption_long = ''",
                f'CREATE INDEX IF NOT EXISTS {table_name}_vector_null_index ON {table_name} (vector) WHERE vector IS NULL',
                f'CREATE INDEX IF NOT EXISTS {table_name}_license_index ON {table_name} (license)',
                f"SELECT vchordrq_prewarm('{table_name}_vector_index')"
            ]
        case 'workers':
            list_sql = [
                f"""CREATE TABLE IF NOT EXISTS {table_name} (
                    id BIGSERIAL PRIMARY KEY,
                    uuid VARCHAR NOT NULL,
                    workflow VARCHAR NOT NULL,
                    last_heartbeat TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""",
                f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_uuid_index ON {table_name} (uuid)',
                f'CREATE INDEX IF NOT EXISTS {table_name}_last_heartbeat_index ON {table_name} (last_heartbeat)',
            ]
        case _:
            raise ValueError(f'Unsupported dataset (2): {dataset}')
            # KEEP this for SDSS algorithm
            # list_sql = [
            #     f"""CREATE TABLE IF NOT EXISTS {table_name} (
            #         id BIGSERIAL PRIMARY KEY,
            #         url VARCHAR NOT NULL,
            #         hash VARCHAR(1024) NOT NULL,
            #         caption VARCHAR NOT NULL DEFAULT '',
            #         caption_long VARCHAR NOT NULL DEFAULT '',
            #         origin_hash VARCHAR(1024) NOT NULL DEFAULT '',
            #         origin_width BIGINT NOT NULL DEFAULT 0,
            #         origin_height BIGINT NOT NULL DEFAULT 0,
            #         origin_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
            #         processed_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
            #         processed_width BIGINT NOT NULL DEFAULT 0,
            #         processed_height BIGINT NOT NULL DEFAULT 0,
            #         aspect_ratio DOUBLE PRECISION NOT NULL DEFAULT 0,
            #         exif JSONB NOT NULL DEFAULT '{EMPTY_OBJECT}',
            #         meta JSONB NOT NULL DEFAULT '{EMPTY_OBJECT}',
            #         vector VECTOR(1152) DEFAULT NULL,
            #         similarity FLOAT NOT NULL DEFAULT 0,
            #         similar_to INT NOT NULL DEFAULT 0,
            #         created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            #         updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            #     )""",
            #     f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_url_index ON {table_name} (url)',
            #     f'CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_hash_index ON {table_name} (hash)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_origin_hash_index ON {table_name} (origin_hash)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_origin_width_index ON {table_name} (origin_width)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_origin_height_index ON {table_name} (origin_height)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_origin_storage_id_index ON {table_name} (origin_storage_id)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_processed_storage_id_index ON {table_name} (processed_storage_id)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_processed_width_index ON {table_name} (processed_width)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_processed_height_index ON {table_name} (processed_height)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_aspect_ratio_index ON {table_name} (aspect_ratio)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_exif_index ON {table_name} USING gin(exif)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_meta_index ON {table_name} USING gin(meta)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_vector_index ON {table_name} USING hnsw(vector vector_cosine_ops)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_similarity_index ON {table_name} (similarity)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_similar_to_index ON {table_name} (similar_to)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_created_at_index ON {table_name} (created_at)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_updated_at_index ON {table_name} (updated_at)',
            #     f'CREATE INDEX IF NOT EXISTS {table_name}_vector_null_index ON {table_name} (vector) WHERE vector IS NULL',
            #     f'CREATE INDEX IF NOT EXISTS pubmed_ts_pubmed_articles ON pubmed.ts_pubmed_articles (article_uuid)',
            # ]
    for sql in list_sql:
        res = execute(sql)
        result.append(res)
        if GlobalConfig.DEBUG:
            logger.info(f'Init: {sql} => {res.statusmessage}')
    return result


def enrich_data(data):
    data = data.copy()  # prevent mutation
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


def insert(dataset, data, deplicate_ignore=[], tail=''):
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
            values
        ])
    result = []
    for sql in list_sql:
        result.append(query(sql[0], sql[1]))
    return result


def url_exists(dataset, url):
    table_name = get_table_name(dataset)
    result = query(
        f'SELECT url FROM {table_name} WHERE url = %s', (url,)
    )
    return len(result) > 0


def snapshot(meta):
    if meta.get('processed_storage_id'):
        return get_url_by_key(meta.get('processed_storage_id'))
    elif meta.get('origin_storage_id'):
        return get_url_by_key(meta.get('origin_storage_id'))
    elif meta.get('url'):
        return meta.get('url')
    elif meta.get('id') is not None:
        return meta.get('id')
    else:
        raise ValueError('No valid identifier found.')


def update_by_id(dataset, id, data, deplicate_ignore=[], tail=''):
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
            f'UPDATE {table_name} SET ({columns}) = ({placeholders}) WHERE id = %s {tail}',
            values + (i,)
        ])
    for sql in list_sql:
        resp, err = None, None
        try:
            resp = query(sql[0], sql[1])
        except UniqueViolation as e:
            err = e
            if deplicate_ignore:
                logger.exception(e)
            else:
                raise e
        except Exception as e:
            raise e
        result.append(resp or err)
    return result


def batch_insert(sql=None, values=None, **kwargs):
    return execute(sql, values, batch=True, **kwargs)


def query(sql=None, values=None, **kwargs):
    cursor = execute(sql, values, **kwargs)
    try:
        columns = [desc[0] for desc in cursor.description]
        results = cursor.fetchall()
        return [dict(zip(columns, row)) for row in results]
    except Exception as e:
        pass
    return cursor


def get_dataset(dataset):
    check_dataset(dataset)
    ds = Empty()

    def init_instant():
        return init(dataset)

    def get_table_name_instant():
        return get_table_name(dataset)

    def url_exists_instant(url):
        return url_exists(dataset, url)

    def insert_instant(data, deplicate_ignore=[], tail=''):
        return insert(
            dataset, data, deplicate_ignore=deplicate_ignore, tail=tail
        )

    def update_by_id_instant(id, data, deplicate_ignore=[], tail=''):
        return update_by_id(
            dataset, id, data, deplicate_ignore=deplicate_ignore, tail=tail
        )

    def execute_instant(sql, values=None, **kwargs):
        return execute(sql, values, **kwargs)

    def query_instant(sql, values=None, **kwargs):
        return query(sql, values, **kwargs)

    def truncate_instant(force=False):
        return truncate(dataset, force=force)

    def exists(meta):
        return url_exists_instant(meta['url'])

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
    'conn',
    'enrich_data',
    'execute',
    'generate_empty_vector',
    'get_dataset',
    'get_table_name',
    'batch_insert',
    'init',
    'insert',
    'query',
    'snapshot',
    'truncate',
    'update_by_id',
    'url_exists',
]
