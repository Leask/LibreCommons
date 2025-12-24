from html import parser
import os
import json
import time
import torch
import logging
import argparse
import psycopg2
import psycopg
import multiprocessing
import glob
import tarfile
import shutil
import threading
import queue
import time
from dataclasses import dataclass
from typing import Optional, Tuple, Any, Dict, List, Sequence, Callable
from sqlalchemy import create_engine, func, exc as sqlalchemy_exc, inspect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.engine import URL
from sqlalchemy import create_engine, func, text, exists
from sqlalchemy.orm import sessionmaker
from sqlalchemy.engine import URL
import boto3
import platform
import sys
from concurrent.futures import ThreadPoolExecutor, Future, ProcessPoolExecutor, TimeoutError as FuturesTimeoutError
from chunk_utils import initialize_sentence_chunker
from PIL import Image
try:
    from pdf2image import convert_from_path
    PDF2IMAGE_AVAILABLE = True
except ImportError:
    PDF2IMAGE_AVAILABLE = False
import glob
import shutil
import tarfile
from pdf_manager import PDFManager
from db_models import Base, TsArxiv, TsProcessingNode, TsArxivEmbedText, TsArxivEmbedTextCleaned, TsArxivEmbedImage, TsMedpub, TsMedpubEmbedText, TsArxivEmbedAbstract, TsArxivEmbedAbstractJinav3, StagingArxivSections, TsArxivSections, StagingArxivEmbedSectionText, TsArxivEmbedSectionText, TsArxivEmbedSectionTextJinav3 #, TsArxivEmbedTextJinav3
from utils import extract_arxiv_id, setup_output_dirs
from app_utils import get_gpu_memory_info, get_node_info, check_database_tables
from s3uploader import BackgroundS3Uploader
from datetime import datetime, timezone, timedelta
import re
from html_tag_converter import HtmlTagConverter
from heading_extractor import HeadingExtractor
import pickle
from contextlib import contextmanager
import configparser
from botocore.config import Config
from botocore.exceptions import ClientError
from pgvector import Vector
from pgvector.psycopg import register_vector
from normalize_pubmed_vectors import truncate_and_normalize

# Suppress HuggingFace tokenizer parallelism warnings when forking processes.
# This is the recommended approach to avoid deadlocks.
os.environ["TOKENIZERS_PARALLELISM"] = "false"

# -------- Thumbnails-only profiling helpers --------
# Toggle via CLI flag --thumb_profile or env THUMB_PROFILE=1
THUMB_PROFILE = False
THUMB_PROFILE_INTERVAL = 10  # seconds
THUMB_PROFILE_PREFIX = "[THUMB-PROFILE]"

def tprof(msg: str):
    if THUMB_PROFILE:
        logging.info(f"{THUMB_PROFILE_PREFIX} {msg}")

_IMAGE_TAG_REGEX = re.compile(r"!\[(.*?)\]\((.*?)\)")


def _strip_markdown_images(markdown_text: str) -> str:
    """Replace embedded image tags with textual placeholders to preserve context."""
    def _replacement(match: re.Match[str]) -> str:
        alt_text = match.group(1).strip()
        return f"[Image: {alt_text}]" if alt_text else "[Image]"

    return _IMAGE_TAG_REGEX.sub(_replacement, markdown_text)


DEFAULT_NORMALIZE_BATCH_SIZE = 500
DEFAULT_NORMALIZE_TARGET_DIM = 256
DEFAULT_NORMALIZE_TOLERANCE = 1e-6
DEFAULT_NORMALIZE_PROGRESS_INTERVAL = 1000
DEFAULT_EMBEDDING_TABLES: Tuple[str, ...] = (
    "ts_arxiv_embed_abstract",
    "ts_arxiv_embed_section_text",
)


@dataclass(frozen=True)
class EmbeddingTableConfig:
    source_table: str
    target_table: str
    id_column: str
    vector_columns: Tuple[str, ...]

    @property
    def cursor_name(self) -> str:
        return self.source_table.replace(".", "_") + "_cursor"


@dataclass
class NormalizationStats:
    rows_seen: int = 0
    rows_written: int = 0
    vectors_written: int = 0
    zero_norm_vectors: int = 0
    non_finite_vectors: int = 0
    too_short_vectors: int = 0


def get_psycopg_connection() -> psycopg.Connection:
    required_env_vars = [
        "POSTGRES_HOST",
        "POSTGRES_PORT",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
    ]
    missing = [var for var in required_env_vars if not os.environ.get(var)]
    if missing:
        raise EnvironmentError(
            "Missing required PostgreSQL environment variables: " + ", ".join(missing)
        )

    conn = psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        port=int(os.environ["POSTGRES_PORT"]),
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        dbname=os.environ["POSTGRES_DB"],
        autocommit=False,
    )
    register_vector(conn)
    return conn


def count_pending_rows(
    conn: psycopg.Connection,
    config: EmbeddingTableConfig,
) -> int:
    sql = (
        f"SELECT COUNT(1) FROM {config.source_table} src "
        f"WHERE NOT EXISTS ("
        f"SELECT 1 FROM {config.target_table} dst "
        f"WHERE dst.{config.id_column} = src.{config.id_column})"
    )
    with conn.cursor() as cur:
        cur.execute(sql)
        result = cur.fetchone()
    return int(result[0]) if result and result[0] is not None else 0


def build_pending_select_sql(config: EmbeddingTableConfig) -> str:
    vector_sql = ", ".join(
        f"src.{column}::vector AS {column}" for column in config.vector_columns
    )
    return (
        f"SELECT src.{config.id_column}, {vector_sql} "
        f"FROM {config.source_table} src "
        f"WHERE NOT EXISTS ("
        f"SELECT 1 FROM {config.target_table} dst "
        f"WHERE dst.{config.id_column} = src.{config.id_column}) "
        f"ORDER BY src.{config.id_column}"
    )


def parse_table_spec(table_spec: str) -> tuple[str, str | None]:
    source, *rest = table_spec.split("->", 1)
    source = source.strip()
    target = rest[0].strip() if rest else None
    if not source:
        raise ValueError(f"Invalid table specification: '{table_spec}'")
    return source, target or None


def split_schema_and_table(name: str) -> tuple[str, str]:
    if "." in name:
        schema, table = name.split(".", 1)
        schema = schema.strip() or "public"
        table = table.strip()
    else:
        schema, table = "public", name.strip()
    if not table:
        raise ValueError("Table name cannot be empty")
    return schema, table


def qualify_table_name(schema: str, table: str) -> str:
    schema = schema.strip() or "public"
    table = table.strip()
    if not table:
        raise ValueError("Table name cannot be empty")
    return f"{schema}.{table}"


def table_exists(conn: psycopg.Connection, schema: str, table: str) -> bool:
    sql = (
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema = %s AND table_name = %s"
    )
    with conn.cursor() as cur:
        cur.execute(sql, (schema, table))
        return cur.fetchone() is not None


def get_primary_key_column(conn: psycopg.Connection, schema: str, table: str) -> str:
    sql = (
        "SELECT a.attname "
        "FROM pg_index i "
        "JOIN pg_attribute a ON a.attrelid = i.indrelid "
        "  AND a.attnum = ANY(i.indkey) "
        "WHERE i.indrelid = %s::regclass "
        "  AND i.indisprimary"
    )
    with conn.cursor() as cur:
        cur.execute(sql, (qualify_table_name(schema, table),))
        rows = cur.fetchall()

    if not rows:
        raise ValueError(
            f"Table {schema}.{table} must have a single-column primary key"
        )
    if len(rows) > 1:
        raise ValueError(
            f"Table {schema}.{table} has a composite primary key; unsupported"
        )
    return rows[0][0]


VECTOR_UDT_NAMES = {"halfvec", "vector"}


def get_vector_columns(conn: psycopg.Connection, schema: str, table: str) -> List[str]:
    sql = (
        "SELECT column_name, udt_name "
        "FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s "
        "ORDER BY ordinal_position"
    )
    with conn.cursor() as cur:
        cur.execute(sql, (schema, table))
        rows = cur.fetchall()

    return [col for col, udt_name in rows if udt_name in VECTOR_UDT_NAMES]


def vacuum_analyze_table(conn: psycopg.Connection, table: str) -> None:
    """Run VACUUM ANALYZE on the specified table using the provided connection."""
    previous_autocommit = conn.autocommit
    try:
        if not previous_autocommit:
            conn.autocommit = True
        logging.info("Running VACUUM ANALYZE on %s", table)
        with conn.cursor() as cur:
            cur.execute(f"VACUUM ANALYZE {table}")
        logging.info("VACUUM ANALYZE completed for %s", table)
    except Exception:
        logging.exception("VACUUM ANALYZE failed for %s", table)
    finally:
        try:
            conn.autocommit = previous_autocommit
        except Exception:
            logging.debug("Unable to restore autocommit state after VACUUM for %s", table)


def ensure_target_columns_exist(
    conn: psycopg.Connection,
    schema: str,
    table: str,
    columns: Sequence[str],
) -> None:
    if not columns:
        return

    sql = (
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s"
    )
    with conn.cursor() as cur:
        cur.execute(sql, (schema, table))
        existing = {row[0] for row in cur.fetchall()}

    missing = [col for col in columns if col not in existing]
    if missing:
        raise ValueError(
            f"Target table {schema}.{table} is missing vector columns: {', '.join(missing)}"
        )


def infer_embedding_table_config(
    conn: psycopg.Connection,
    table_spec: str,
) -> EmbeddingTableConfig:
    source_spec, target_spec = parse_table_spec(table_spec)
    src_schema, src_table = split_schema_and_table(source_spec)
    tgt_schema, tgt_table = (
        split_schema_and_table(target_spec)
        if target_spec
        else (src_schema, f"{src_table}_srv")
    )

    if not table_exists(conn, src_schema, src_table):
        raise ValueError(f"Source table {src_schema}.{src_table} does not exist")
    if not table_exists(conn, tgt_schema, tgt_table):
        raise ValueError(f"Target table {tgt_schema}.{tgt_table} does not exist")

    vector_columns = get_vector_columns(conn, src_schema, src_table)
    if not vector_columns:
        raise ValueError(
            f"No vector columns (halfvec/vector) found on {src_schema}.{src_table}"
        )

    ensure_target_columns_exist(conn, tgt_schema, tgt_table, vector_columns)
    id_column = get_primary_key_column(conn, src_schema, src_table)

    return EmbeddingTableConfig(
        source_table=qualify_table_name(src_schema, src_table),
        target_table=qualify_table_name(tgt_schema, tgt_table),
        id_column=id_column,
        vector_columns=tuple(vector_columns),
    )


def upsert_normalized_embedding_row(
    conn: psycopg.Connection,
    config: EmbeddingTableConfig,
    row_id: int,
    column_updates: Dict[str, Sequence[float]],
) -> None:
    if not column_updates:
        return

    columns: List[str] = [config.id_column]
    placeholders: List[str] = ["%s"]
    params: List[object] = [row_id]
    assignments: List[str] = []

    for column in config.vector_columns:
        if column not in column_updates:
            continue
        columns.append(column)
        placeholders.append("%s::vector::halfvec")
        params.append(Vector(column_updates[column]))
        assignments.append(f"{column} = EXCLUDED.{column}")

    if not assignments:
        return

    sql = (
        f"INSERT INTO {config.target_table} ({', '.join(columns)}) "
        f"VALUES ({', '.join(placeholders)}) "
        f"ON CONFLICT ({config.id_column}) DO UPDATE SET {', '.join(assignments)}"
    )

    with conn.cursor() as cur:
        cur.execute(sql, params)


def normalize_embeddings_for_table(
    conn: psycopg.Connection,
    config: EmbeddingTableConfig,
    *,
    target_dim: int,
    tolerance: float,
    batch_size: int,
    progress_interval: int = DEFAULT_NORMALIZE_PROGRESS_INTERVAL,
) -> NormalizationStats:
    stats = NormalizationStats()

    pending = count_pending_rows(conn, config)
    logging.info(
        "Found %d pending rows for %s -> %s",
        pending,
        config.source_table,
        config.target_table,
    )
    if pending == 0:
        return stats

    select_sql = build_pending_select_sql(config)
    batch_size = max(1, batch_size)
    logging.info(
        "Beginning batch truncate+normalize processing for %s (batch_size=%d, progress_interval=%d)",
        config.source_table,
        batch_size,
        progress_interval,
    )
    logging.info(
        "Progress reflects work staged in the current transaction; changes become visible after commit at table completion."
    )

    try:
        with conn.cursor(name=config.cursor_name) as cur:
            cur.itersize = batch_size
            cur.execute(select_sql)

            while True:
                rows = cur.fetchmany(batch_size)
                if not rows:
                    break

                for row in rows:
                    stats.rows_seen += 1
                    row_id = row[0]
                    updates: Dict[str, Sequence[float]] = {}

                    for column, raw_values in zip(
                        config.vector_columns, row[1:]
                    ):
                        if raw_values is None:
                            continue

                        normalized, reason = truncate_and_normalize(
                            raw_values,
                            target_dim,
                            tolerance,
                        )

                        if normalized is None:
                            if reason == "zero_norm":
                                stats.zero_norm_vectors += 1
                            elif reason == "non_finite":
                                stats.non_finite_vectors += 1
                            elif reason == "too_short":
                                stats.too_short_vectors += 1
                            else:
                                logging.debug(
                                    "Skipping row %s column %s due to %s",
                                    row_id,
                                    column,
                                    reason,
                                )
                            continue

                        updates[column] = normalized

                    if updates:
                        upsert_normalized_embedding_row(conn, config, row_id, updates)
                        stats.rows_written += 1
                        stats.vectors_written += len(updates)

                    if (
                        progress_interval
                        and stats.rows_seen % progress_interval == 0
                    ):
                        logging.info(
                            "Normalized %d rows (%d prepared for commit) for %s",
                            stats.rows_seen,
                            stats.rows_written,
                            config.source_table,
                        )
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()
        vacuum_analyze_table(conn, config.target_table)

    return stats


def normalize_embedding_tables(
    table_names: Sequence[str],
    *,
    target_dim: int = DEFAULT_NORMALIZE_TARGET_DIM,
    tolerance: float = DEFAULT_NORMALIZE_TOLERANCE,
    batch_size: int = DEFAULT_NORMALIZE_BATCH_SIZE,
) -> None:
    if not table_names:
        table_names = list(DEFAULT_EMBEDDING_TABLES)

    conn = get_psycopg_connection()
    try:
        seen: set[str] = set()
        for table_name in table_names:
            if table_name in seen:
                logging.debug(
                    "Skipping duplicate table entry '%s' in normalization request",
                    table_name,
                )
                continue
            seen.add(table_name)

            config = infer_embedding_table_config(conn, table_name)
            logging.info(
                "Starting normalization for %s -> %s",
                config.source_table,
                config.target_table,
            )
            stats = normalize_embeddings_for_table(
                conn,
                config,
                target_dim=target_dim,
                tolerance=tolerance,
                batch_size=batch_size,
            )
            logging.info(
                "Finished normalization for %s -> %s: processed %d rows, committed %d rows, normalized %d vectors (zero=%d, non_finite=%d, too_short=%d)",
                config.source_table,
                config.target_table,
                stats.rows_seen,
                stats.rows_written,
                stats.vectors_written,
                stats.zero_norm_vectors,
                stats.non_finite_vectors,
                stats.too_short_vectors,
            )
    finally:
        conn.close()

class S3ConfigManager:
    def __init__(self, conf_path="~/.config/rclone/rclone.conf", default_service="s3"):
        self.conf_path = os.path.expanduser(conf_path)
        self.default_service = default_service
        self.configs = self._parse_conf()

    def _parse_conf(self):
        if not os.path.exists(self.conf_path):
            raise FileNotFoundError(f"rclone config not found at {self.conf_path}")

        config = configparser.ConfigParser()
        config.read(self.conf_path)

        s3_configs = {}
        for section in config.sections():
            if config.get(section, 'type', fallback='') == 's3':
                s3_configs[section] = dict(config[section])

        if not s3_configs:
            raise ValueError("No S3 configurations found in rclone.conf")

        return s3_configs

    def get_config(self, service=None):
        service = service or self.default_service
        if service not in self.configs:
            raise ValueError(f"No S3 config for service '{service}'")
        return self.configs[service]

    def get_client(self, service=None, **kwargs):
        cfg = self.get_config(service)
        sig_ver = 's3' if cfg.get('v2_auth') == 'true' else 's3v4'
        if cfg.get('provider') == 'SeaweedFS':
            sig_ver = 's3v4'
            logging.info("Forcing signature_version='s3v4' for SeaweedFS provider, ignoring v2_auth if set.")

        client_cfg = Config(
            connect_timeout=120,
            read_timeout=120,
            retries={"max_attempts": 3, "mode": "standard"},
            signature_version=sig_ver,
            s3={"addressing_style": "path"},
            max_pool_connections=50,
        )

        boto_session = boto3.session.Session()
        return boto_session.client(
            "s3",
            endpoint_url=cfg.get('endpoint'),
            aws_access_key_id=cfg.get('access_key_id'),
            aws_secret_access_key=cfg.get('secret_access_key'),
            region_name=cfg.get('region'),
            config=client_cfg,
            **kwargs
        )

def parse_s3_uri(uri: str) -> tuple[str, str, str]:
    """
    Parse an S3-like URI of the form [service]://[bucket]/[prefix]

    Args:
        uri: The URI to parse

    Returns:
        tuple: (service, bucket, prefix)

    Raises:
        ValueError: If the URI is invalid
    """
    if not uri or not uri.endswith('/'):
        uri += '/'  # Ensure trailing slash for consistency

    parts = uri.split('://', 1)
    if len(parts) != 2:
        raise ValueError(f"Invalid URI format: {uri}")

    service_part, path_part = parts
    service = service_part or 's3'

    if not path_part:
        raise ValueError(f"URI must include bucket after :// , got {uri}")

    bucket_end = path_part.find('/')
    if bucket_end == -1:
        bucket = path_part
        prefix = ''
    else:
        bucket = path_part[:bucket_end]
        prefix = path_part[bucket_end + 1:]

    if not bucket:
        raise ValueError(f"Bucket name required in URI: {uri}")

    return service, bucket, prefix

def _section_extraction_worker(args):
    """Worker function to extract sections and puts the result on a queue."""
    tar_path_str, table_mode, only_introduction, q = args
    from html_tag_converter import HtmlTagConverter
    from heading_extractor import HeadingExtractor
    import tarfile
    import json
    import logging
    import os

    log = logging.getLogger(f"worker-{os.path.basename(tar_path_str)}")
    try:
        with tarfile.open(tar_path_str, "r") as tar:
            meta_mem = next((m for m in tar.getmembers() if m.name.endswith("meta.json")), None)
            source_id = None
            if meta_mem:
                meta = json.load(tar.extractfile(meta_mem))
                source_id = str(meta.get("source_id"))

            if not source_id:
                 hash_from_filename = os.path.basename(tar_path_str).replace('.tar','').replace('artifacts_','')
                 source_id = hash_from_filename
                 log.debug(f"%s: no source_id in meta.json, using hash from filename: %s", tar_path_str, source_id)

            md_mem = next((m for m in tar.getmembers() if m.name.endswith("markdown_mineru.md")), None)
            if not md_mem:
                log.debug("%s: no markdown file, skipped", tar_path_str)
                return None

            raw_text = tar.extractfile(md_mem).read().decode("utf-8", "replace")

            # Clean HTML and extract headings
            cleaned_text = HtmlTagConverter(table_mode=table_mode).clean_html(raw_text, source_id)
            he = HeadingExtractor()
            metadata = he.extract_and_categorize_headings(cleaned_text)

            # Get introduction text
            intro_sections = he.get_category_sections(metadata, 'introduction')
            intro_text = None
            if intro_sections:
                section_info = intro_sections[0]
                section_text = he.extract_section_content(cleaned_text, section_info['start_char'], section_info['end_char'])
                original_match = section_info['original_match']
                if section_text.startswith(original_match):
                    section_text = section_text[len(original_match):]
                intro_text = section_text.lstrip()

            conclusion_text = None
            if not only_introduction:
                # Get conclusion text
                conclusion_sections = he.get_category_sections(metadata, 'conclusion')
                if conclusion_sections:
                    section_info = conclusion_sections[0]
                    section_text = he.extract_section_content(cleaned_text, section_info['start_char'], section_info['end_char'])
                    original_match = section_info['original_match']
                    if section_text.startswith(original_match):
                        section_text = section_text[len(original_match):]
                    conclusion_text = section_text.lstrip()

            if (intro_text and intro_text.strip()) or (conclusion_text and conclusion_text.strip()):
                q.put({
                    "source_id": source_id,
                    "introduction_text": intro_text.strip() if intro_text else None,
                    "conclusion_text": conclusion_text.strip() if conclusion_text else None,
                })

    except Exception as e:
        # Instead of logging here, pass the exception back to the main process
        # so it can be logged centrally. This avoids logging config issues in workers.
        q.put(RuntimeError(f"Worker failed on {os.path.basename(tar_path_str)}: {e}"))

def setup_logging():
    """Initializes logging for the application."""
    LOG_DIR = "logs"
    os.makedirs(LOG_DIR, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log_filename = os.path.join(LOG_DIR, f"arxivapp_{timestamp}.log")

    # Get the root logger and clear any existing handlers
    logger = logging.getLogger()
    if logger.hasHandlers():
        logger.handlers.clear()
    logger.setLevel(logging.INFO)

    # Create a formatter
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)-8s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    # Create a file handler
    file_handler = logging.FileHandler(log_filename, mode='a', encoding='utf-8')
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # Create a stream handler for console output
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    # Quieten noisy loggers
    logging.getLogger('html_tag_converter').setLevel(logging.WARNING)
    # Also quieten sentence-transformers to let its progress bar display correctly
    logging.getLogger('sentence_transformers').setLevel(logging.WARNING)

    logging.info(f"Logging initialized. Log file: {log_filename}")

def create_db_engine(db_url_obj: URL):
    """
    Creates a SQLAlchemy engine.

    Args:
        db_url_obj: The SQLAlchemy URL object for the database.

    Returns:
        A SQLAlchemy Engine instance.
    """
    logging.info("Creating direct engine for DB...")
    # Use a creator function for the non-SOCKS path as well for consistency
    def direct_creator():
        return psycopg2.connect(
            user=db_url_obj.username,
            password=db_url_obj.password,
            host=db_url_obj.host,
            port=db_url_obj.port,
            dbname=db_url_obj.database,
            connect_timeout=30 # Connection establishment timeout
        )
    engine = create_engine(db_url_obj, creator=direct_creator, future=True,
                           pool_size=20,
                           max_overflow=20,
                           pool_recycle=3600)
    return engine

if platform.system().lower().startswith("win"):
    torch.backends.cuda.enable_flash_sdp(False)
    torch.backends.cuda.enable_mem_efficient_sdp(False)

# try:
#     from mistral_ocr import MistralOCRConverter
# except ImportError:
#     pass

# try:
#     from pypandoc_converter import PypandocPDFConverter
# except ImportError:
#     pass

# try:
#     from markitdown_converter import MarkItDownConverter
# except ImportError:
#     pass


# MinerU converter (optional - only needed for PDF processing with MinerU)
MINERU_AVAILABLE = False
try:
    from mineru_converter import MineruConverter
    MINERU_AVAILABLE = True
    logging.info("✅ MineruConverter import successful")
except ImportError as e:
    logging.warning(f"⚠️  MineruConverter not available: {e}")
    logging.info("MinerU functionality will be disabled. This is fine if you're only using embedding features.")

    # Create a placeholder class to avoid NameError issues
    class MineruConverter:
        def __init__(self, *args, **kwargs):
            raise ImportError("MinerU is not installed. Install it to use MinerU converter functionality.")

try:
    from jats_converter import JatsConverter
except ImportError:
    pass

try:
    from chunker_base import TextChunker
    from sentence_chunker import SentenceChunker
except ImportError:
    pass

try:
    from gemma_embedding import GemmaEmbedding
except ImportError:
    pass

try:
    from snowflake_siglip2_embedding import SnowflakeSigLIP2Embedding, prepare_content_for_embedding
except ImportError:
    pass

try:
    from jina_embeddings_v3 import JinaEmbeddingsV3Embedding
except ImportError:
    pass

GLOBAL_SENTENCE_CHUNKER_GPU = None
GLOBAL_SENTENCE_CHUNKER_CPU = None

_control_chars = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")

def sanitize(text: str) -> str:
    """Remove chars disallowed in PostgreSQL text/varchar columns."""
    return _control_chars.sub("", text)

def get_converter(converter_type, save_dir, persistent_converter=None):
    """Initialize and return the appropriate converter based on type."""
    if converter_type == "mistral":
        if 'MistralOCRConverter' not in globals():
            logging.error("Error: MistralOCRConverter is not available.")
            logging.error("Please ensure the mistralai package is installed: pip install mistralai")
            return None

        converter = MistralOCRConverter.load_response(save_dir)
        if not converter:
            try:
                converter = MistralOCRConverter()
            except ValueError as e:
                logging.error(f"Error: {e}")
                return None
    elif converter_type == "pypandoc":
        if 'PypandocPDFConverter' not in globals():
            logging.error("Error: PypandocPDFConverter is not available.")
            logging.error("Please ensure pdf2docx and pypandoc_binary packages are installed: pip install pdf2docx pypandoc_binary")
            return None

        converter = PypandocPDFConverter.load_response(save_dir)
        if not converter:
            try:
                converter = PypandocPDFConverter()
            except ImportError as e:
                logging.error(f"Error: {e}")
                logging.error("Please ensure pdf2docx and pypandoc_binary packages are installed: pip install pdf2docx pypandoc_binary")
                return None
    elif converter_type == "markitdown":
        if 'MarkItDownConverter' not in globals():
            logging.error("Error: MarkItDownConverter is not available.")
            logging.error("Please ensure the markitdown package is installed: pip install markitdown")
            return None

        converter = MarkItDownConverter.load_response(save_dir)
        if not converter:
            try:
                converter = MarkItDownConverter(enable_plugins=False)
            except ImportError as e:
                logging.error(f"Error: {e}")
                logging.error("Please ensure the markitdown package is installed: pip install markitdown")
                return None
    elif converter_type == "mineru":
        # Check if MinerU is actually available
        if not MINERU_AVAILABLE:
            logging.error("Error: MinerU converter requested but MineruConverter is not available.")
            logging.error("Please install MinerU dependencies or use a different converter.")
            logging.error("To install MinerU: pip install magic-pdf[full]")
            return None
        if 'MineruConverter' not in globals():
            logging.error("Error: MineruConverter is not available.")
            logging.error("Please ensure the mineru package is installed from source")
            return None

        save_debug_files = getattr(persistent_converter, 'save_debug_files', False) if persistent_converter else False

        if persistent_converter is not None and isinstance(persistent_converter, MineruConverter):
            logging.info("Using persistent MineruConverter instance (models remain in VRAM)")
            converter = persistent_converter

            if hasattr(converter, 'response'):
                converter.response = None
            if hasattr(converter, 'markdown'):
                converter.markdown = None

            saved_converter = MineruConverter.load_response(save_dir)
            if saved_converter:
                logging.info("Found existing Mineru response - will only extract/process, not convert")
                converter.response = saved_converter.response
                converter.markdown = saved_converter.markdown

            return converter

        try:
            converter = MineruConverter(save_debug_files=save_debug_files)
            logging.info(f"Initialized new MineruConverter with save_debug_files={save_debug_files}")

            saved_converter = MineruConverter.load_response(save_dir)
            if saved_converter:
                logging.info("Found existing Mineru response - will only extract/process, not convert")
                converter.response = saved_converter.response
                converter.markdown = saved_converter.markdown
        except ImportError as e:
            logging.error(f"Error: {e}")
            logging.error("Please ensure the mineru package is installed from source")
            return None
    elif converter_type == "jats":
        if 'JatsConverter' not in globals():
            logging.error("Error: JatsConverter is not available.")
            logging.error("Please ensure the jats_converter module is available")
            # Debug: show what converters are available
            available_converters = [k for k in globals().keys() if 'Converter' in k]
            logging.error(f"Available converters in globals: {available_converters}")
            return None

        converter = JatsConverter.load_response(save_dir)
        if not converter:
            try:
                converter = JatsConverter()
            except Exception as e:
                logging.error(f"Error initializing JatsConverter: {e}")
                return None
    else:
        logging.error(f"Error: Unknown converter type: {converter_type}")
        return None

    return converter

def process_document(file_path, arxiv_id, converter, save_dir, file_type="pdf", config=None):
    """Process a document (PDF or NXML) to extract text and images."""
    has_existing_response = hasattr(converter, 'response') and converter.response

    if not has_existing_response:
        logging.info(f"Processing {file_type.upper()} with {converter.__class__.__name__}...")

        if file_type == "nxml":
            ocr_response = converter.convert(file_path)
            markdown_text = converter.markdown
        else:
            if isinstance(converter, MineruConverter):
                ocr_response = converter.convert(
                    file_path,
                    backend       = config.get('mineru_backend', 'pipeline'),
                    server_url    = config.get('mineru_server_url'),
                    parse_method  = config.get('mineru_parse_method', 'auto'),
                    lang          = config.get('mineru_lang', 'en'),
                    start_page_id = 0,
                    end_page_id   = (config.get('mineru_first_pages') or 0) - 1 if config.get('mineru_first_pages') else None,
                    formula_enable= config.get('mineru_formula_enable', True),
                    table_enable  = config.get('mineru_table_enable', True),
                    output_images = not config.get('mineru_no_images_output', False),
                )
            else:
                ocr_response = converter.convert(file_path)
            markdown_text = converter.markdown

        converter.save_response(save_dir)
    else:
        logging.info(f"Using existing {converter.__class__.__name__} response")
        ocr_response = converter.response
        markdown_text = converter.markdown

    if config.get('mineru_no_images_output'):
        markdown_text = _strip_markdown_images(markdown_text)
        saved_images = {}
        logging.info("Skipping image extraction because --no_images_output is set.")
    else:
        logging.info("Extracting and saving images...")
        saved_images = converter.extract_images(save_dir, arxiv_id)

    converter_type = converter.__class__.__name__.replace("Converter", "").lower()
    if saved_images:
        logging.info(f"Successfully saved {len(saved_images)} images.")

        updated_markdown = converter.get_markdown(saved_images)

        logging.info(f"Updated markdown with {len(saved_images)} image references")
    else:
        logging.info("No images were extracted.")
        if not converter.supports_images:
            logging.info(f"This is expected for the {converter_type} converter which doesn't support direct image extraction.")
        updated_markdown = markdown_text

    # For JATS converter, skip saving markdown since jats_full_text.md is already saved
    if converter_type != 'jats':
        markdown_filename = os.path.join(save_dir, f"markdown_{converter_type}.md")
        with open(markdown_filename, "w", encoding="utf-8", errors="surrogatepass") as f:
            # Clean surrogate characters from the markdown content
            cleaned_markdown = updated_markdown.encode('utf-8', errors='ignore').decode('utf-8')
            f.write(cleaned_markdown)
        logging.info(f"Markdown saved to {markdown_filename}")
    else:
        markdown_filename = os.path.join(save_dir, "jats_full_text.md")  # Use existing JATS file
        logging.info(f"JATS markdown already saved as {markdown_filename}")

    return ocr_response, updated_markdown, saved_images, markdown_filename

def process_arxiv_document(arxiv_id, file_path, config, model=None, processor=None):
    """Process an arXiv document (PDF or NXML) and return embedding, path, content list, and metadata."""
    save_dir = setup_output_dirs(config['hash'], config['output_dir'])
    keep_artifacts = config.get('keep_artifacts', False)

    # Determine file type
    file_ext = os.path.splitext(file_path)[1].lower()
    if file_ext == '.nxml':
        file_type = 'nxml'
        # Force converter type to jats for NXML files
        config['converter_type'] = 'jats'
    else:
        file_type = 'pdf'

    converter_type = config['converter_type'].lower()
    logging.info(f"Using {converter_type} converter for {file_type.upper()} to markdown")

    logging.info("Checking for existing converter response...")

    persistent_converter = config.get('persistent_converter')
    converter = get_converter(converter_type, save_dir, persistent_converter)
    if not converter:
        logging.error(f"Failed to initialize converter of type {converter_type}")
        return None, None, None, config['source_id'], config['title'], config['url']

    if converter and hasattr(converter, 'response') and converter.response:
        logging.info(f"Using existing {converter_type} response")
        ocr_response = converter.response
        markdown_text = converter.markdown
        if config.get('mineru_no_images_output'):
            markdown_text = _strip_markdown_images(markdown_text)
            saved_images = {}
            logging.info("Skipping image extraction because --no_images_output is set.")
        else:
            logging.info("Extracting and saving images from cached response...")
            saved_images = converter.extract_images(save_dir, arxiv_id)
        markdown_filename = os.path.join(save_dir, f"markdown_{converter_type}.md")
        with open(markdown_filename, "w", encoding="utf-8", errors="surrogatepass") as f:
            # Clean surrogate characters from the markdown content
            cleaned_markdown = markdown_text.encode('utf-8', errors='ignore').decode('utf-8')
            f.write(cleaned_markdown)
    else:
        ocr_response, markdown_text, saved_images, markdown_filename = process_document(
            file_path, arxiv_id, converter, save_dir, file_type, config
        )

    # Clean HTML from markdown before embedding
    if hasattr(ocr_response, 'pages'):
        html_cleaner = HtmlTagConverter()
        for page in ocr_response.pages:
            if hasattr(page, 'markdown') and page.markdown:
                page.markdown = html_cleaner.clean_html(page.markdown, config.get('source_id'))

    if config['skip_embedding']:
        logging.info("Skipping embedding generation as requested")
        return None, None, None, config['source_id'], config['title'], config['url']

    config['use_images'] = converter.supports_images and not config.get('text_only', False)

    if 'embedder' in config and config['embedder'] is not None:
        embedder = config['embedder']
    else:
        logging.error("Error: No embedder provided in config. Embedder selection should be handled by ArxivManager.")
        return None, None, None, config['source_id'], config['title'], config['url']

    embedding, embedding_path = embedder.embed(
        ocr_response,
        saved_images,
        save_dir,
        arxiv_id=config['arxiv_id'],
        converter_type=config['converter_type'],
        use_images=config['use_images'],
        batch_size=config.get('batch_size', 4),
        max_image_size=config['max_image_size'],
        max_images=config.get('max_images', 200),
        chunker_type=config['chunker_type'],
        sentence_chunker_on_gpu=config.get('sentence_chunker_on_gpu', False),
        keep_artifacts=keep_artifacts
    )

    content_list = embedder.last_content_list

    logging.info("Processing complete!")
    logging.info(f"- Original file: {file_path}")
    logging.info(f"- Markdown text: {markdown_filename}")
    logging.info(f"- Converter: {converter_type}")
    logging.info(f"- Images: {len(saved_images)} extracted")
    logging.info(f"- Embedding: {'Generated' if embedding is not None else 'Failed to generate'}")
    if embedding is not None:
        logging.info(f"- Embedding path: {embedding_path}")
        logging.info(f"- Number of embeddings: {len(embedding) if isinstance(embedding, list) else 1}")

    return embedding, embedding_path, content_list, config['source_id'], config['title'], config['url']

def _fetch_abstract_batch(session_factory, AbstractTable, batch_size, stop_flag, q):
    while not stop_flag.is_set():
        sess = session_factory()
        try:
            sess.execute(text("SET lock_timeout = '2s'"))

            rows = (
                sess.query(TsArxiv.id, TsArxiv.abstract)
                .filter(
                    TsArxiv.abstract.isnot(None),
                    TsArxiv.abstract != "",
                    ~exists().where(AbstractTable.id == TsArxiv.id),
                )
                .order_by(TsArxiv.id)
                .limit(batch_size)
                .with_for_update(skip_locked=True)
                .all()
            )
            payload = [(r.id, r.abstract) for r in rows]
            sess.commit()

            if not payload:
                q.put(None)
                break

            q.put(payload)
        except Exception as e:
            sess.rollback()
            logging.exception("Prefetcher error - retrying: %s", e)
            time.sleep(1)
        finally:
            sess.close()

def _insert_abstract_upserts(session_factory, AbstractTable, upserts) -> int:
    """Return number of rows inserted; may raise on unrecoverable error."""
    sess = session_factory()
    try:
        stmt = (
            pg_insert(AbstractTable)
            .values(upserts)
            .on_conflict_do_nothing(index_elements=["id"])
        )
        sess.execute(text("SET LOCAL statement_timeout = '60s'"))
        res = sess.execute(stmt)
        sess.commit()
        return res.rowcount
    finally:
        sess.close()

def remove_null_bytes(text: str) -> str:
    """Remove null bytes from string to make it PostgreSQL-safe."""
    return text.replace('\x00', '')

class ArxivManager:
    def __init__(self, db_url=None, processed_ids_file='processed_ids.json', source='url',
                db_fetch_batch_size=None, url_throttle_seconds=10,
                converter_type="mineru", text_only=False, skip_embedding=False,
                max_image_size=256, batch_size=4, max_images=200, chunker_type="sentence",
                output_dir=None, use_s3=False, s3_upload_artifacts: Optional[str] = None,
                s3_upload_format: str = "tar",
                preload_model=True, sentence_chunker_on_gpu=False, pdf_only=False,
                jats_only=False, embed_only=False, thumbnails_only=False,
                embedder_type="snowflake_siglip2", save_debug_files=False,
                keep_artifacts=False, category_filter=None, priority_mode=False,
                min_citation_count: Optional[int] = None,
                heartbeat_interval=5, is_abstract_embedding_mode=False,
                is_strip_html_mode=False, is_pickle_embedding_mode=False,
                mineru_backend="pipeline", mineru_server_url=None,
                mineru_parse_method="auto", mineru_lang="en",
                mineru_first_pages=None, mineru_no_images_output=False,
                mineru_table_enable=True, mineru_formula_enable=True,
                batch_size_pdf=5, num_download_workers=8,
                url_max_concurrent: Optional[int] = None,
                s3_no_url_fallback: bool = False,
                s3_upload_workers: Optional[int] = None,
                s3_upload_queue_size: Optional[int] = None,
                s3_upload_timeout_seconds: Optional[int] = None,
                s3_auto_create_bucket: Optional[bool] = None,
                table_arxiv_embed_text=None, table_arxiv_embed_image=None,
                table_arxiv_embed_text_cleaned=None, table_arxiv_embed_abstract=None,
                table_arxiv_embed_abstract_jinav3=None, table_medpub_embed_text=None,
                table_staging_arxiv_sections=None, table_ts_arxiv_sections=None,
                table_staging_arxiv_embed_section_text=None,
                table_ts_arxiv_embed_section_text=None,
                table_ts_arxiv_embed_section_text_jinav3=None,
                is_section_tars_mode: bool = False, source_uri: str = 'url',
                max_processing_started_age_hours: Optional[float] = None,
                embed_abstracts: bool = False,
                skip_chunk_embeddings: bool = True,
                **kwargs):
        if table_arxiv_embed_text:
            TsArxivEmbedText.__table__.name = table_arxiv_embed_text
            TsArxivEmbedText.__tablename__ = table_arxiv_embed_text
        if table_arxiv_embed_image:
            TsArxivEmbedImage.__table__.name = table_arxiv_embed_image
            TsArxivEmbedImage.__tablename__ = table_arxiv_embed_image
        if table_arxiv_embed_text_cleaned:
            TsArxivEmbedTextCleaned.__table__.name = table_arxiv_embed_text_cleaned
            TsArxivEmbedTextCleaned.__tablename__ = table_arxiv_embed_text_cleaned
        if table_arxiv_embed_abstract:
            TsArxivEmbedAbstract.__table__.name = table_arxiv_embed_abstract
            TsArxivEmbedAbstract.__tablename__ = table_arxiv_embed_abstract
        if table_arxiv_embed_abstract_jinav3:
            TsArxivEmbedAbstractJinav3.__table__.name = table_arxiv_embed_abstract_jinav3
            TsArxivEmbedAbstractJinav3.__tablename__ = table_arxiv_embed_abstract_jinav3
        if table_medpub_embed_text:
            TsMedpubEmbedText.__table__.name = table_medpub_embed_text
            TsMedpubEmbedText.__tablename__ = table_medpub_embed_text
        if table_staging_arxiv_sections:
            StagingArxivSections.__table__.name = table_staging_arxiv_sections
            StagingArxivSections.__tablename__ = table_staging_arxiv_sections
        if table_ts_arxiv_sections:
            TsArxivSections.__table__.name = table_ts_arxiv_sections
            TsArxivSections.__tablename__ = table_ts_arxiv_sections
        if table_staging_arxiv_embed_section_text:
            StagingArxivEmbedSectionText.__table__.name = table_staging_arxiv_embed_section_text
            StagingArxivEmbedSectionText.__tablename__ = table_staging_arxiv_embed_section_text
        if table_ts_arxiv_embed_section_text:
            TsArxivEmbedSectionText.__table__.name = table_ts_arxiv_embed_section_text
            TsArxivEmbedSectionText.__tablename__ = table_ts_arxiv_embed_section_text
        if table_ts_arxiv_embed_section_text_jinav3:
            TsArxivEmbedSectionTextJinav3.__table__.name = table_ts_arxiv_embed_section_text_jinav3
            TsArxivEmbedSectionTextJinav3.__tablename__ = table_ts_arxiv_embed_section_text_jinav3

        self.app_version = "1.1.0"
        self.is_abstract_embedding_mode = is_abstract_embedding_mode
        self.is_strip_html_mode = is_strip_html_mode
        self.is_pickle_embedding_mode = is_pickle_embedding_mode
        self.is_section_tars_mode = is_section_tars_mode

        self.heartbeat_running = False
        self.heartbeat_thread = None
        self.heartbeat_interval = heartbeat_interval
        self.processed_docs_count = 0 # Counter for successfully processed documents
        self.failed_docs_count = 0    # Counter for failed documents
        self.permanent_failure_keys = set()  # Track records that should not be retried this session
        self.max_processing_started_age_hours = (
            float(max_processing_started_age_hours)
            if max_processing_started_age_hours is not None else None
        )
        self._table_columns_cache: dict[str, set[str]] = {}
        self.embed_abstracts = bool(embed_abstracts)
        self.skip_chunk_embeddings = bool(skip_chunk_embeddings)
        self._abstract_embed_log_printed = False
        self._chunk_embed_log_printed = False
        logging.info("ArxivManager embed_abstracts=%s skip_chunk_embeddings=%s", self.embed_abstracts, self.skip_chunk_embeddings)

        if sum([pdf_only, jats_only, embed_only, thumbnails_only]) > 1:
            raise ValueError("Only one of pdf_only, jats_only, embed_only, or thumbnails_only can be True")

        if pdf_only or self.is_strip_html_mode:
            skip_embedding = True
            preload_model = False
            logging.info("PDF-only mode: Embedding generation and model loading disabled")

        if jats_only:
            skip_embedding = True
            preload_model = False
            converter_type = 'jats'  # Force JATS converter
            logging.info("JATS-only mode: Processing MedPub JATS files, embedding generation and model loading disabled")

        if embed_only:
            preload_model = True
            logging.info("Embed-only mode: Loading embedding model for embedding generation")

        if thumbnails_only:
            skip_embedding = True
            preload_model = False
            text_only = True  # No need to process images from PDFs
            converter_type = None  # Don't load any converter for thumbnails_only
            logging.info("Thumbnails-only mode: PDF thumbnail generation only, no PDF conversion or embedding")

        if source == 's3':
            logging.info(f"S3 URL fallback disabled: {'yes' if s3_no_url_fallback else 'no'}")

        if torch.cuda.is_available() and sentence_chunker_on_gpu is None:
            sentence_chunker_on_gpu = True
            logging.info("CUDA available: Defaulting to using GPU for SentenceTransformer")

        self.processed_ids_file = processed_ids_file
        self.source = source
        # self.internal_batch_size = internal_batch_size # This line removed, db_fetch_batch_size set below
        self.url_throttle_seconds = url_throttle_seconds

        self.cache_dir = '.arxivcache'
        os.makedirs(self.cache_dir, exist_ok=True)

        self.converter_type = converter_type
        self.text_only = text_only
        self.skip_embedding = skip_embedding
        self.pdf_only = pdf_only
        self.jats_only = jats_only
        self.thumbnails_only = thumbnails_only
        self.max_image_size = max_image_size
        self.embedder_internal_batch_size = batch_size # Renamed from batch_size
        self.max_images = max_images
        self.chunker_type = chunker_type
        self.output_dir = output_dir or "artifacts"
        self.sentence_chunker_on_gpu = sentence_chunker_on_gpu
        self.s3_upload_artifacts = s3_upload_artifacts
        self.s3_upload_format = (s3_upload_format or "tar").lower()
        if self.s3_upload_format not in {"tar", "markdown"}:
            raise ValueError(f"Unsupported s3_upload_format: {self.s3_upload_format}")
        if self.s3_upload_artifacts:
            logging.info(f"S3 upload format configured: {self.s3_upload_format}")
        self.save_debug_files = save_debug_files

        # Store S3 uploader tuning knobs early (used during _init_db)
        self.s3_upload_workers = s3_upload_workers
        self.s3_upload_queue_size = s3_upload_queue_size
        self.s3_upload_timeout_seconds = s3_upload_timeout_seconds
        self.s3_auto_create_bucket = bool(s3_auto_create_bucket) if s3_auto_create_bucket is not None else False
        self.s3_no_url_fallback = s3_no_url_fallback

        # MinerU VLM options
        self.mineru_backend      = mineru_backend
        self.mineru_server_url   = mineru_server_url
        self.mineru_parse_method = mineru_parse_method
        self.mineru_lang         = mineru_lang
        self.mineru_first_pages      = mineru_first_pages
        self.mineru_no_images_output = mineru_no_images_output
        self.mineru_table_enable     = mineru_table_enable
        self.mineru_formula_enable   = mineru_formula_enable
        self.mineru_conversion_batch_size = batch_size_pdf # Renamed from batch_size_pdf
        self.mineru_conversion_timeout_seconds = 300  # 5 minute watchdog for MinerU conversions
        self._status_suffix = str(self.mineru_first_pages) if self.mineru_first_pages else ""

        self.keep_artifacts = keep_artifacts
        self.category_filter = category_filter
        self.priority_mode = priority_mode
        self.min_citation_count = min_citation_count
        self.use_s3 = use_s3  # Store use_s3 as instance variable
        logging.info(f"Priority mode: {'enabled' if self.priority_mode else 'disabled'}")
        if self.min_citation_count is not None:
            logging.info(f"Citation filter: requiring citation_count >= {self.min_citation_count}")

        self.using_conversion_pipeline = False

        # Process source/source_uri BEFORE DB/S3 init
        self.source_uri = source_uri
        # Log inputs for clarity
        logging.info(f"CLI source={source}, source_uri={self.source_uri}")
        if source == 's3':
            if not self.source_uri or self.source_uri == 'url':
                raise ValueError("--source s3 requires a non-'url' --source_uri like service://bucket/prefix/")
            try:
                self.source = 's3'
                self.s3_download_service, self.download_bucket, self.s3_download_prefix = parse_s3_uri(self.source_uri)
                self.s3_download_prefix = self.s3_download_prefix or 'arxiv/'
                logging.info(f"Using S3 for downloads: service={self.s3_download_service}, bucket={self.download_bucket}, prefix={self.s3_download_prefix}")
            except ValueError as e:
                logging.error(f"Failed to parse source_uri '{self.source_uri}': {e}")
                raise ValueError(f"Invalid source_uri: {e}")
        else:
            self.source = 'url'
            logging.info("Source set to URL-based downloads")

        # Now init DB and S3 based on the discovered services
        self._init_db(db_url)

        self.sentence_chunker = None
        # Load sentence chunker only if:
        # 1. chunker_type is "sentence"
        # 2. Embeddings are not globally skipped
        # 3. Not in pdf_only mode (which implies skip_embedding)
        # 4. Not in abstract_embedding_mode (which doesn't use the sentence chunker for full docs)
        load_sentence_chunker_model = (
            chunker_type == "sentence" and
            not self.skip_embedding and
            not self.skip_chunk_embeddings and
            not self.is_strip_html_mode and
            not self.pdf_only and
            not self.is_abstract_embedding_mode and
            not self.is_pickle_embedding_mode and
            not self.is_section_tars_mode
        )
        if load_sentence_chunker_model:
            try:
                cuda_available = torch.cuda.is_available()
                use_gpu = cuda_available and (sentence_chunker_on_gpu or sentence_chunker_on_gpu is None)

                if use_gpu:
                    self.sentence_chunker = initialize_sentence_chunker(use_cpu=False)
                    logging.info(f"SentenceTransformer model preloaded on CUDA and will remain in memory")
                    if torch.cuda.is_available():
                        device_name = torch.cuda.get_device_name(torch.cuda.current_device())
                        logging.info(f"Using GPU: {device_name}")
                else:
                    self.sentence_chunker = initialize_sentence_chunker(use_cpu=True)
                    logging.info("SentenceTransformer model preloaded on CPU and will remain in memory")
                    if cuda_available:
                        logging.info("CUDA is available but not being used for SentenceTransformer due to configuration")
            except Exception as e:
                logging.warning(f"Warning: Failed to preload SentenceTransformer model: {e}")
        elif pdf_only:
            logging.info("PDF-only mode: Skipping SentenceTransformer model initialization")

        self.persistent_converter = None
        self._persistent_converter_kwargs = None
        if converter_type == "mineru" and not thumbnails_only:
            if not MINERU_AVAILABLE:
                raise ValueError(
                    f"MinerU converter requested but MineruConverter is not available.\n"
                    f"Please install MinerU dependencies: pip install magic-pdf[full]\n"
                    f"Or use a different converter with --converter argument."
                )

            logging.info("🔍 DEBUGGING: Starting MinerU initialization...")

            # Check if MineruConverter is available in globals
            if 'MineruConverter' not in globals():
                available_converters = [k for k in globals().keys() if 'Converter' in k]
                raise ImportError(f"❌ FATAL: MineruConverter not found in globals!\n"
                                f"Available converters: {available_converters}\n"
                                f"Check if 'from mineru_converter import MineruConverter' succeeded")

            logging.info("✅ MineruConverter found in globals")

            # Check if we can create an instance
            logging.info("🔧 Creating MineruConverter instance...")
            try:
                self._persistent_converter_kwargs = {
                    "save_debug_files": self.save_debug_files,
                    "batch_temp_dir": os.path.join(self.output_dir, "batch_temp"),
                }
                self.persistent_converter = MineruConverter(**self._persistent_converter_kwargs)
                logging.info("✅ MineruConverter instance created successfully")
            except Exception as create_error:
                import traceback
                raise RuntimeError(f"❌ FATAL: Failed to create MineruConverter instance!\n"
                                f"Error: {create_error}\n"
                                f"Full traceback:\n{traceback.format_exc()}")

            # Verify it has the batch method
            if not hasattr(self.persistent_converter, 'convert_batch'):
                converter_methods = [method for method in dir(self.persistent_converter) if not method.startswith('_')]
                raise AttributeError(f"❌ FATAL: MineruConverter missing convert_batch method!\n"
                                f"Available methods: {converter_methods}\n"
                                f"Your MineruConverter version doesn't support batching")

            logging.info("✅ convert_batch method verified")

            # Test that it's actually callable
            if not callable(getattr(self.persistent_converter, 'convert_batch')):
                raise TypeError("❌ FATAL: convert_batch exists but is not callable!")

            logging.info("✅ convert_batch is callable")

            # Show GPU memory state
            if torch.cuda.is_available():
                memory_after = get_gpu_memory_info()
                logging.info("🎮 GPU memory after loading MineruConverter:")
                logging.info(f"  Device: {memory_after['device']}")
                logging.info(f"  Used: {memory_after['used_memory_gb']} GB")
                logging.info(f"  Allocated: {memory_after['memory_allocated_gb']} GB")
                logging.info("🔥 MineruConverter models loaded and ready for batch processing")
            else:
                logging.warning("⚠️  No CUDA available - MinerU will run on CPU (very slow)")

            logging.info("🚀 MINERU BATCH PROCESSING READY!")

        elif converter_type == "none":
            logging.info("Converter usage disabled (--converter none). Assuming pre-generated artifacts.")

        # Verify initialization succeeded
        if converter_type == "mineru" and self.persistent_converter is None:
            raise RuntimeError("❌ FATAL: MinerU initialization appeared to succeed but persistent_converter is still None!")

        self.model = None
        self.processor = None
        self.embedder_type = embedder_type

        # Initialize batch collections for efficient database updates (thread-safe)
        import threading
        self.completed_medpub_records = []
        self.failed_medpub_records = []
        self.batch_lock = threading.Lock()  # Protect batch collections

        self.embedder = None

        self.num_download_workers = num_download_workers
        self.db_fetch_batch_size = db_fetch_batch_size if db_fetch_batch_size is not None else 30 # Default to 30
        logging.info(f"Database fetch batch size (db_fetch_batch_size) set to: {self.db_fetch_batch_size}")

        # self.download_target_inflight = 20 # Removed

        # Intermediate buffer for records fetched from DB, maxsize provides backpressure.
        self.db_record_buffer_maxsize = self.db_fetch_batch_size * 2
        self.db_record_buffer = queue.Queue(maxsize=self.db_record_buffer_maxsize)
        logging.info(f"DB record buffer initialized with maxsize: {self.db_record_buffer_maxsize}")
        # self.db_buffer_target_fill_level = self.db_fetch_batch_size * 2 # Removed
        self.DB_RECORDS_SENTINEL = object() # Sentinel for DB record fetching loop
        self.active_download_futures_list = [] # For heartbeat monitoring
        self.pdf_processing_consumer_thread_ref = None # For heartbeat monitoring
        # self.max_active_download_submissions = self.num_download_workers * 3 # Removed
        # self.download_pipeline_target_fill_level = self.num_download_workers * 4 # Removed
        logging.info(f"Download backpressure will be based on download_queue.maxsize")

        self.url_download_lock = threading.Lock() # Lock for serializing URL downloads
        # Configurable concurrency for URL downloads (defaults to 4 in thumbnails-only, else 1)
        self.url_max_concurrent = (
            url_max_concurrent
            if url_max_concurrent is not None
            else (4 if (self.thumbnails_only and self.source == 'url') else 1)
        )
        self._url_download_sem = threading.Semaphore(max(1, int(self.url_max_concurrent)))
        logging.info(
            f"URL download concurrency set to {self.url_max_concurrent}"
            + (" (auto for thumbnails-only)" if url_max_concurrent is None and self.thumbnails_only and self.source == 'url' else "")
        )
        self._url_last_start = 0.0 # time of the previous successful *start* of a URL download
        # Shared HTTP session (lazy-init) for connection pooling
        self._http_session = None

        # --- download_queue sizing and check ---
        # The conceptual "producer effective chunk size" for items going into download_queue
        # is num_download_workers, as that's the max parallelism of actual downloads.
        producer_effective_chunk_size = self.num_download_workers

        min_size_based_on_producer = producer_effective_chunk_size * 3 # Buffer for 3 sets of parallel downloads
        min_size_based_on_consumer = self.mineru_conversion_batch_size * 3 if self.mineru_conversion_batch_size > 0 else 15
        absolute_min_queue_size = 20 # Ensure it's at least the target inflight size

        calculated_maxsize = max(min_size_based_on_producer, min_size_based_on_consumer, absolute_min_queue_size)
        self.download_queue = queue.Queue(maxsize=calculated_maxsize)
        logging.info(f"Download queue initialized with maxsize: {self.download_queue.maxsize} "
                     f"(Target inflight * 3: {min_size_based_on_producer}, Consumer batches * 3: {min_size_based_on_consumer}, Absolute min: {absolute_min_queue_size})")

        # Startup check for download queue capacity
        required_min_capacity_for_check = int(producer_effective_chunk_size * 2.5) # e.g., num_workers * 2.5

        if self.download_queue.maxsize < required_min_capacity_for_check:
            error_msg = (
                f"Download queue capacity ({self.download_queue.maxsize}) is too small relative to the number of download workers.\n"
                f"  Number of download workers (num_download_workers): {self.num_download_workers}\n"
                f"  Required minimum queue capacity for check (num_download_workers * 2.5): {required_min_capacity_for_check}\n"
                f"  Calculated download_queue.maxsize: {self.download_queue.maxsize}\n"
                f"Please adjust parameters like --mineru_conversion_batch_size or --num_download_workers if using non-default values, "
                f"or report as a bug if using defaults."
            )
            logging.error(error_msg)
            raise ValueError(error_msg)

        logging.info(f"Download queue capacity check passed: maxsize={self.download_queue.maxsize}, effective producer chunk (num_workers)={producer_effective_chunk_size}, required_min_capacity_for_check={required_min_capacity_for_check}")

        self.download_executor = ThreadPoolExecutor(max_workers=self.num_download_workers, thread_name_prefix='downloader')
        self.DOWNLOAD_SENTINEL = object() # Sentinel to signal end of downloads

        if not self.skip_embedding and not pdf_only:
            if embedder_type == "gemma3":
                from gemma_embedding import GemmaEmbedding
                self.embedder = GemmaEmbedding(model=self.model, processor=self.processor)
                logging.info(f"Initialized Gemma 3 embedder with model ID: {self.embedder.model_id}")
            elif embedder_type == "snowflake_siglip2":
                try:
                    from snowflake_siglip2_embedding import SnowflakeSigLIP2Embedding
                    # Avoid loading image model in modes without images
                    load_image_model = not (self.is_abstract_embedding_mode or self.is_section_tars_mode or self.is_pickle_embedding_mode)
                    self.embedder = SnowflakeSigLIP2Embedding(load_image_model=load_image_model)
                    logging.info(f"Initialized Snowflake/SigLIP2 embedder with model ID: {self.embedder.model_id}, load_image_model={load_image_model}")
                except ImportError as e:
                    logging.error(f"Error loading Snowflake/SigLIP2 embedder: {e}")
                    raise ImportError
            elif embedder_type == "jinav3":
                try:
                    from jina_embeddings_v3 import JinaEmbeddingsV3Embedding
                    self.embedder = JinaEmbeddingsV3Embedding()
                    logging.info(f"Initialized Jina Embeddings V3 embedder with model ID: {self.embedder.model_id}")
                except ImportError as e:
                    logging.error(f"Error loading Jina Embeddings V3 embedder: {e}")
                    raise ImportError
            else:
                logging.warning(f"Unknown embedder type: {embedder_type}")
                raise NotImplementedError

    def _download_task(self, record: Any):
        """Downloads a single record's PDF and puts (record, file_path_or_None) onto the download_queue."""
        file_path = None
        try:
            if self.source == 's3':
                file_path = self._download_from_s3(record)
            else: # 'url'
                file_path = self._download_from_url_with_retries(record)

            if file_path and os.path.exists(file_path):
                logging.info(f"Successfully downloaded {record.paper_id} to {file_path}")
                self.download_queue.put((record, file_path))
            else:
                logging.error(f"Failed to download or validate {record.paper_id}. Path: {file_path}")
                self._update_record_status(new_status='failed', record_id=record.id)
                self.download_queue.put((record, None)) # Signal failure for this record
        except Exception as e:
            logging.exception(f"Error during download task for {record.paper_id}: {e}")
            self._update_record_status(new_status='failed', record_id=record.id)
            self.download_queue.put((record, None)) # Signal failure

    def _consumer_processing_loop(self):
        """Consumes from download_queue, batches items, and processes them."""
        logging.info("Consumer processing loop started.")
        processed_files_in_session = 0

        while True:
            current_batch_records = []
            current_batch_files = []

            try:
                # First, try to get at least one item (blocking)
                try:
                    item = self.download_queue.get(timeout=10)  # Longer timeout for first item
                except queue.Empty:
                    # If we can't get even one item after 10 seconds, check if we're done
                    if hasattr(self, '_consumer_saw_sentinel') and self._consumer_saw_sentinel:
                        logging.info("Consumer: No items available and sentinel seen. Exiting.")
                        break
                    else:
                        logging.debug("Consumer: Timeout waiting for first item, retrying...")
                        continue

                # Handle sentinel immediately
                if item is self.DOWNLOAD_SENTINEL:
                    logging.info("Consumer: DOWNLOAD_SENTINEL received.")
                    self._consumer_saw_sentinel = True
                    self.download_queue.task_done()
                    break

                # Process the first item
                record, file_path = item
                if self._should_skip_record_due_to_permanent_failure(record, file_path):
                    self.download_queue.task_done()
                    continue

                if file_path:
                    current_batch_records.append(record)
                    current_batch_files.append(file_path)
                else:
                    logging.warning(f"Consumer: Skipping record {self._format_record_for_log(record)} due to download failure.")
                    self.failed_docs_count += 1
                self.download_queue.task_done()

                # Now try to collect more items for the batch, but don't wait too long
                max_wait_for_batch = 2  # Maximum 2 seconds to collect a full batch
                batch_start_time = time.time()

                while (len(current_batch_files) < self.mineru_conversion_batch_size and
                    (time.time() - batch_start_time) < max_wait_for_batch):
                    try:
                        # Short timeout to avoid blocking too long
                        item = self.download_queue.get(timeout=0.5)

                        if item is self.DOWNLOAD_SENTINEL:
                            logging.info("Consumer: DOWNLOAD_SENTINEL received while collecting batch.")
                            self._consumer_saw_sentinel = True
                            self.download_queue.task_done()
                            break

                        record, file_path = item
                        if self._should_skip_record_due_to_permanent_failure(record, file_path):
                            self.download_queue.task_done()
                            continue

                        if file_path:
                            current_batch_records.append(record)
                            current_batch_files.append(file_path)
                        else:
                            logging.warning(f"Consumer: Skipping record {self._format_record_for_log(record)} due to download failure.")
                            self.failed_docs_count += 1
                        self.download_queue.task_done()

                    except queue.Empty:
                        # No more items immediately available
                        break

                # Check queue size to decide processing strategy
                queue_size = self.download_queue.qsize()
                batch_size = len(current_batch_files)

                # ADAPTIVE LOGIC: Avoid batch processing if queue is backing up
                use_individual_processing = False

                # If queue is getting full (>50% capacity), process individually
                if queue_size > (self.download_queue.maxsize * 0.5):
                    use_individual_processing = True
                    reason = f"queue filling up ({queue_size}/{self.download_queue.maxsize})"

                # If we have a small batch AND items waiting, process individually
                elif batch_size < self.mineru_conversion_batch_size and queue_size > 0:
                    use_individual_processing = True
                    reason = f"small batch ({batch_size}) with {queue_size} items waiting"

                # If batch is very small (≤2), always process individually
                elif batch_size <= 2:
                    use_individual_processing = True
                    reason = f"very small batch ({batch_size})"

                if use_individual_processing:
                    logging.info(f"🔄 Processing {batch_size} items individually - {reason}")
                    self._process_batch_individually(current_batch_records, current_batch_files)
                else:
                    logging.info(f"🚀 Processing batch of {batch_size} PDFs with MinerU batch processing (queue: {queue_size})")
                    self._process_batch_with_mineru(current_batch_records, current_batch_files)

                processed_files_in_session += len(current_batch_files)
                self.processed_docs_count += len(current_batch_files)

            except Exception as e_outer:
                logging.exception(f"Consumer: Unexpected error in outer loop: {e_outer}")
                time.sleep(5)

        logging.info(f"Consumer processing loop finished. Processed {processed_files_in_session} files in this session.")

    def start_processing_with_batching(self, max_session_records=None): # Renamed batch_size
        """Orchestrates PDF downloading (producer) and MinerU processing (consumer) using a queue."""
        if self.converter_type != "mineru":
            logging.warning(f"Converter is {self.converter_type}, not mineru. Falling back to standard processing.")
            # Fallback to the old start_processing or handle as an error
            # For now, let's assume this method is only called if converter is mineru,
            # or we can call the old start_processing here.
            # For simplicity, this example will proceed assuming it's for MinerU.
            # If you want a fallback:
            # self.start_processing(batch_size=batch_size)
            # return
            pass # Assuming main() logic ensures this is called for MinerU

        self.using_conversion_pipeline = True
        self._log_abstract_embedding_state()

        logging.info(f"Starting producer-consumer processing for MinerU. DB fetch max_session_records: {max_session_records}, MinerU mineru_conversion_batch_size: {self.mineru_conversion_batch_size}")

        self._consumer_saw_sentinel = False # Reset sentinel flag for the consumer
        consumer_thread = threading.Thread(target=self._consumer_processing_loop, name="ConsumerThread")
        pdf_processing_consumer_thread = consumer_thread # Rename for clarity
        pdf_processing_consumer_thread.start()
        self.pdf_processing_consumer_thread_ref = pdf_processing_consumer_thread

        # Start the dedicated DB record fetching thread
        db_fetcher_thread = threading.Thread(
            target=self._db_record_fetching_loop,
            args=(max_session_records, pdf_processing_consumer_thread), # Pass consumer thread for its liveness check
            name="DBRecordFetcherThread"
        )
        db_fetcher_thread.start()

        total_records_submitted_for_download = 0
        active_download_futures = []
        db_records_finished_sentinel_received = False

        # Download Submitter Loop
        while True:
            if not pdf_processing_consumer_thread.is_alive() and not db_records_finished_sentinel_received:
                logging.warning("Download Submitter: PDF processing consumer thread is not alive. Stopping submission.")
                break

            # Prune completed futures from the instance list first
            self.active_download_futures_list = [f for f in self.active_download_futures_list if not f.done()]

            # BACKPRESSURE: Check if combined active downloads and download_queue size meets/exceeds download_queue.maxsize
            current_pipeline_fill = len(self.active_download_futures_list) + self.download_queue.qsize()
            if current_pipeline_fill >= self.download_queue.maxsize: # Use download_queue.maxsize as the threshold
                logging.debug(f"Download Submitter: Download pipeline fill ({current_pipeline_fill}) meets or exceeds download_queue.maxsize ({self.download_queue.maxsize}). "
                              f"({len(self.active_download_futures_list)} active DL tasks + {self.download_queue.qsize()} in DL Q). Pausing submission for 1s.")
                time.sleep(1) # Pause briefly
                continue      # Re-check conditions

            record_to_download = None
            if not db_records_finished_sentinel_received:
                try:
                    # Get a record from the DB record buffer. This blocks if empty.
                    record_to_download = self.db_record_buffer.get(timeout=1)
                    if record_to_download is self.DB_RECORDS_SENTINEL:
                        logging.info("Download Submitter: Received DB_RECORDS_SENTINEL. No more new records from DB.")
                        db_records_finished_sentinel_received = True
                        record_to_download = None # Don't process sentinel as a record
                    elif record_to_download:
                        logging.debug(f"Download Submitter: Got record {record_to_download.paper_id} from DB buffer.")
                except queue.Empty:
                    # DB buffer is empty, check if DB fetching is done or still running
                    if not db_fetcher_thread.is_alive() and self.db_record_buffer.empty():
                        logging.info("Download Submitter: DB fetcher thread dead and buffer empty. Assuming all DB records processed or fetcher failed.")
                        # Attempt a final non-blocking get in case sentinel was just added
                        try:
                            final_item = self.db_record_buffer.get_nowait()
                            if final_item is self.DB_RECORDS_SENTINEL:
                                db_records_finished_sentinel_received = True
                        except queue.Empty:
                            pass
                        if not db_records_finished_sentinel_received:
                             db_records_finished_sentinel_received = True
                             logging.warning("Download Submitter: DB_RECORDS_SENTINEL not received but fetcher thread is dead and buffer empty. Proceeding as if finished.")
                    else:
                        logging.debug("Download Submitter: DB record buffer empty, or fetcher still running. Will retry get.")
                        # Loop will continue and try get() again.

            if record_to_download:
                future = self.download_executor.submit(self._download_task, record_to_download)
                self.active_download_futures_list.append(future) # Use instance variable
                total_records_submitted_for_download += 1
                logging.info(f"Download Submitter: Submitted download task for {record_to_download.paper_id}. Total submitted: {total_records_submitted_for_download}.")

            # Prune completed futures from the instance list
            self.active_download_futures_list = [f for f in self.active_download_futures_list if not f.done()]

            # Check for loop termination condition
            if db_records_finished_sentinel_received and not self.active_download_futures_list and self.db_record_buffer.empty():
                # Ensure all submitted tasks are truly done and buffer is drained (including sentinel)
                all_futures_done = all(f.done() for f in self.active_download_futures_list)
                if all_futures_done:
                    logging.info("Download Submitter: All DB records processed and all submitted download tasks completed.")
                    break
                else:
                    logging.debug("Download Submitter: DB sentinel received, buffer empty, but some download futures still active. Waiting...")
                    time.sleep(1)
            elif not record_to_download and not db_records_finished_sentinel_received:
                # This case means queue.get timed out, and we are still expecting records.
                # No specific action needed here other than letting the loop continue.
                # The debug message for "DB record buffer empty, or fetcher still running" covers this.
                pass


        logging.info(f"Download Submitter: Loop finished. Total download tasks submitted: {total_records_submitted_for_download}.")

        # Wait for the DB fetcher thread to complete its run.
        logging.info("Download Submitter: Waiting for DB record fetching thread to complete...")
        db_fetcher_thread.join()
        logging.info("Download Submitter: DB record fetching thread completed.")

        # Shutdown download executor only after DB fetcher is done and all tasks submitted by this loop are done.
        logging.info("Download Submitter: Shutting down download executor.")
        self.download_executor.shutdown(wait=True)
        logging.info("Download Submitter: Download executor shut down. All downloads attempted.")

        self.download_queue.put(self.DOWNLOAD_SENTINEL)
        logging.info("Download Submitter: DOWNLOAD_SENTINEL placed in PDF processing queue.")

        pdf_processing_consumer_thread.join()
        self.pdf_processing_consumer_thread_ref = None
        logging.info("Consumer thread joined. Processing complete.")

    def _db_record_fetching_loop(self, max_session_records_total, pdf_processing_consumer_thread_ref):
        """Fetches records from the database and puts them into db_record_buffer."""
        logging.info("DB Fetcher: Starting database record fetching loop.")
        records_fetched_this_session = 0

        # get_unprocessed_records itself handles batching from DB (db_fetch_batch_size)
        # and respects max_session_records_total for the overall session.
        try:
            for record_copy in self.get_unprocessed_records(total_limit=max_session_records_total):
                if not pdf_processing_consumer_thread_ref.is_alive():
                    logging.warning("DB Fetcher: PDF processing consumer thread is not alive. Stopping DB fetching.")
                    break # Exit the loop, sentinel will be put in finally

                # The put operation will block if db_record_buffer is full (maxsize reached).
                # This provides natural backpressure.
                # Removed timeout: put will now block indefinitely if queue is full.
                self.db_record_buffer.put(record_copy, block=True)
                records_fetched_this_session += 1
                logging.debug(f"DB Fetcher: Added {record_copy.paper_id} to DB record buffer. Buffer size: {self.db_record_buffer.qsize()}/{self.db_record_buffer.maxsize}")
                # The 'except queue.Full' block related to the timeout on put is removed as it's no longer applicable.
        except Exception as e:
            logging.exception(f"DB Fetcher: Error during get_unprocessed_records iteration: {e}")
        finally:
            # Signal that all records have been fetched from the DB or an error occurred
            # Removed timeout: put will now block indefinitely if queue is full.
            self.db_record_buffer.put(self.DB_RECORDS_SENTINEL, block=True)
            logging.info(f"DB Fetcher: Finished fetching or loop terminated. Put DB_RECORDS_SENTINEL. Total fetched in session: {records_fetched_this_session}")
            # The 'except queue.Full' block related to the timeout on sentinel put is removed.

    def process_downloaded_record_batch(self, record_batch: list, file_paths: list):
        """Process a batch with smart dispatch to avoid pipeline blocking."""
        if not record_batch or not file_paths:
            return

        batch_size = len(record_batch)
        queue_size = self.download_queue.qsize()

        # Smart dispatch logic to avoid blocking
        use_individual = False
        reason = ""

        # If queue is getting full (>50% capacity), process individually
        if queue_size > (self.download_queue.maxsize * 0.5):
            use_individual = True
            reason = f"queue filling up ({queue_size}/{self.download_queue.maxsize})"

        # If we have a small batch AND items waiting, process individually
        elif batch_size < self.mineru_conversion_batch_size and queue_size > 0:
            use_individual = True
            reason = f"small batch ({batch_size}) with {queue_size} items waiting"

        # If batch is very small (≤2), always process individually
        elif batch_size <= 2:
            use_individual = True
            reason = f"very small batch ({batch_size})"

        if use_individual:
            logging.info(f"🔄 Dispatching {batch_size} items for individual processing - {reason}")
            self._process_batch_individually(record_batch, file_paths)
        else:
            logging.info(f"🚀 Dispatching batch of {batch_size} PDFs for MinerU batch processing (queue: {queue_size})")
            self._process_batch_with_mineru(record_batch, file_paths)

    def _run_with_timeout(self, func, timeout_seconds: int, *args, **kwargs):
        """Execute func with a timeout using a temporary thread executor."""
        if timeout_seconds is None or timeout_seconds <= 0:
            return func(*args, **kwargs)

        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mineru-call")
        future = executor.submit(func, *args, **kwargs)
        try:
            return future.result(timeout=timeout_seconds)
        except FuturesTimeoutError as exc:
            future.cancel()
            raise TimeoutError(f"Operation timed out after {timeout_seconds} seconds") from exc
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def _reset_persistent_converter(self):
        """Recreate the MinerU converter after a timeout or fatal failure."""
        if self.converter_type != "mineru":
            return
        if not self._persistent_converter_kwargs:
            logging.warning("Cannot reset MinerU converter: persistent kwargs not set.")
            return

        try:
            logging.info("Reinitializing MinerU converter after timeout/failure...")
            self.persistent_converter = MineruConverter(**self._persistent_converter_kwargs)
            logging.info("MinerU converter reinitialized successfully.")
        except Exception as exc:
            logging.exception(f"Failed to reinitialize MinerU converter: {exc}")
            self.persistent_converter = None

    def _make_record_key(self, record):
        if record is None:
            return None
        record_id = getattr(record, 'id', None)
        if record_id is not None:
            try:
                return ('id', int(record_id))
            except (TypeError, ValueError):
                return ('id', str(record_id))
        record_hash = getattr(record, 'hash', None)
        if record_hash:
            return ('hash', str(record_hash))
        paper_id = getattr(record, 'paper_id', None)
        if paper_id:
            return ('paper_id', str(paper_id))
        return None

    def _format_record_for_log(self, record):
        key = self._make_record_key(record)
        if not key:
            return '<unknown record>'
        scope, value = key
        return f"{scope}={value}"

    def _remember_permanent_failure(self, record):
        key = self._make_record_key(record)
        if key:
            self.permanent_failure_keys.add(key)
        return key

    def _should_skip_record_due_to_permanent_failure(self, record, file_path=None):
        key = self._make_record_key(record)
        if not key or key not in self.permanent_failure_keys:
            return False

        ident = self._format_record_for_log(record)
        logging.info(f"Consumer: Skipping record {ident} due to prior permanent failure.")

        if file_path:
            try:
                if os.path.exists(file_path):
                    os.remove(file_path)
            except Exception as cleanup_err:
                logging.warning(f"Failed to remove cached file {file_path}: {cleanup_err}")

        if record is not None:
            record_id = getattr(record, 'id', None)
            record_hash = getattr(record, 'hash', None)
            if record_id is not None:
                self._update_record_status(new_status='failed', record_id=record_id)
            elif record_hash:
                self._update_record_status(new_status='failed', hash_id=record_hash)

        return True

    def _process_batch_individually(self, record_batch, file_paths):
        """Process records individually when MinerU batch might block the pipeline."""
        logging.info(f"Processing {len(record_batch)} records individually to keep pipeline flowing...")

        for i, (record, file_path) in enumerate(zip(record_batch, file_paths)):
            individual_start_time = time.time()
            try:
                logging.info(f"📄 Individual processing {i+1}/{len(record_batch)}: {record.paper_id}")

                # Create output directory
                save_dir = setup_output_dirs(record.hash, self.output_dir)

                # Update status if not PDF-only
                if not self.pdf_only:
                    self._update_record_status(new_status='embedding', record_id=record.id)

                # Use individual convert (not batch) - this keeps models in memory
                logging.info(f"🔧 Converting {record.paper_id} individually with persistent models...")
                if not file_path or not os.path.isfile(file_path):
                    logging.warning(
                        "Skipping %s: cached PDF missing (%s) after timeout/cleanup.",
                        record.paper_id,
                        file_path,
                    )
                    self._remember_permanent_failure(record)
                    self._update_record_status(new_status='failed', record_id=record.id)
                    continue
                try:
                    self._run_with_timeout(
                        self.persistent_converter.convert,
                        self.mineru_conversion_timeout_seconds,
                        file_path,
                        backend=self.mineru_backend,
                        lang=self.mineru_lang,
                        parse_method=self.mineru_parse_method,
                        server_url=self.mineru_server_url,
                        start_page_id=0,
                        end_page_id=(self.mineru_first_pages - 1) if self.mineru_first_pages else None,
                        formula_enable=self.mineru_formula_enable,
                        table_enable=self.mineru_table_enable,
                        output_images=not self.mineru_no_images_output,
                    )
                except TimeoutError:
                    record_ident = self._format_record_for_log(record)
                    logging.error(
                        f"MinerU individual conversion timed out after {self.mineru_conversion_timeout_seconds}s for {record_ident}. Marking as failed."
                    )
                    self._remember_permanent_failure(record)
                    self.failed_docs_count += 1
                    self._update_record_status(new_status='failed', record_id=record.id)
                    self._reset_persistent_converter()
                    try:
                        if os.path.exists(file_path):
                            os.remove(file_path)
                    except Exception as cleanup_err:
                        logging.warning(f"Failed to remove cached file {file_path}: {cleanup_err}")
                    if os.path.isdir(save_dir) and not self.keep_artifacts:
                        try:
                            shutil.rmtree(save_dir)
                        except Exception as cleanup_err:
                            logging.warning(f"Failed to remove save dir {save_dir}: {cleanup_err}")
                    continue

                # Extract images (respect --no_images_output)
                if self.mineru_no_images_output:
                    logging.info(
                        f"🖼️  Skipping image extraction for {record.paper_id} because --no_images_output is set."
                    )
                    images = {}
                    markdown_content = _strip_markdown_images(self.persistent_converter.markdown or "")
                else:
                    logging.info(f"🖼️  Extracting images for {record.paper_id}")
                    images = self.persistent_converter.extract_images(save_dir, record.paper_id)
                    markdown_content = (
                        self.persistent_converter.get_markdown(images)
                        if images
                        else self.persistent_converter.markdown
                    )

                # Save markdown
                markdown_filename = os.path.join(save_dir, f"markdown_{self.converter_type}.md")
                with open(markdown_filename, "w", encoding="utf-8", errors="surrogatepass") as f:
                    cleaned_markdown = (markdown_content or "").encode('utf-8', errors='ignore').decode('utf-8')
                    f.write(cleaned_markdown)

                # Save converter metadata
                meta_path = os.path.join(save_dir, f"{self.converter_type}_converter.json")
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump({
                        "converter": f"{self.converter_type.title()}Converter",
                        "has_images": bool(images),
                        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "individual_processed": True
                    }, f, indent=2)

                # Handle PDF-only mode
                if self.skip_embedding or self.pdf_only:
                    if self.s3_upload_artifacts and self.s3_uploader:
                        # Add metadata for downstream processing
                        meta = {"source_id": record.id, "title": record.title, "url": record.url}
                        with open(os.path.join(save_dir, "meta.json"), "w") as f:
                            json.dump(meta, f, indent=2)

                        task_id = self._queue_artifact_upload(
                            save_dir,
                            cached_file_path=file_path,
                            on_success=lambda _task: self._update_record_status(new_status='converted', record_id=record.id),
                            on_failure=lambda _task: self._update_record_status(new_status='failed', record_id=record.id),
                        )
                        if task_id:
                            logging.info(f"Queued individual result {record.paper_id} for S3 upload: {task_id}")
                        else:
                            logging.warning(f"S3 upload skipped for {record.paper_id}; no task queued.")
                            self._update_record_status(new_status='failed', record_id=record.id)
                    else:
                        self._update_record_status(new_status='converted', record_id=record.id)

                else:
                    # Handle embedding logic if needed
                    if self.embedder and not self.skip_chunk_embeddings:
                        # Create mock OCR response for embedder
                        class OCRPage:
                            def __init__(self, page_num, markdown_content):
                                self.page_num = page_num
                                self.markdown = markdown_content

                        class OCRResponse:
                            def __init__(self, pages_list):
                                self.pages = pages_list

                        from html_tag_converter import HtmlTagConverter
                        html_cleaner = HtmlTagConverter()
                        cleaned_markdown_for_embedding = html_cleaner.clean_html(self.persistent_converter.markdown, record.id)
                        ocr_response = OCRResponse([OCRPage(1, cleaned_markdown_for_embedding)])

                        # Generate embeddings
                        embedding, embedding_path = self.embedder.embed(
                            ocr_response,
                            images,
                            save_dir,
                            arxiv_id=record.paper_id,
                            converter_type=self.converter_type,
                            use_images=not self.text_only and bool(images),
                            batch_size=self.embedder_internal_batch_size,
                            max_image_size=self.max_image_size,
                            max_images=self.max_images,
                            chunker_type=self.chunker_type,
                            sentence_chunker_on_gpu=self.sentence_chunker_on_gpu,
                            keep_artifacts=self.keep_artifacts
                        )

                        if embedding is not None:
                            content_list = self.embedder.last_content_list
                            # Save embeddings to database
                            save_successful = self._save_chunk_embeddings(
                                record.hash, embedding, content_list,
                                record.id, record.title, record.url
                            )

                            if save_successful:
                                self._update_record_status(new_status='completed', record_id=record.id)
                            else:
                                record_ident = self._format_record_for_log(record)
                                logging.error(f"Failed to save embeddings for {record_ident}")
                                self._remember_permanent_failure(record)
                                self._update_record_status(new_status='failed', record_id=record.id)
                        else:
                            record_ident = self._format_record_for_log(record)
                            logging.error(f"Failed to generate embeddings for {record_ident}")
                            self._remember_permanent_failure(record)
                            self._update_record_status(new_status='failed', record_id=record.id)

                    # Handle S3 upload for embedded content
                    if self.s3_upload_artifacts and self.s3_uploader:
                        task_id = self._queue_artifact_upload(save_dir, cached_file_path=file_path)
                        if task_id:
                            logging.info(f"Queued individual result {record.paper_id} for S3 upload: {task_id}")
                        else:
                            logging.warning(f"S3 upload skipped for {record.paper_id}; no task queued.")
                    elif not self.keep_artifacts:
                        # Clean up if not keeping artifacts and not uploading
                        if os.path.exists(save_dir) and os.path.isdir(save_dir):
                            shutil.rmtree(save_dir)

                individual_time = time.time() - individual_start_time
                logging.info(f"✅ Individual processing completed: {record.paper_id} ({individual_time:.2f}s)")

            except Exception as e:
                individual_time = time.time() - individual_start_time
                record_ident = self._format_record_for_log(record)
                logging.error(f"❌ Error in individual processing for {record_ident} after {individual_time:.2f}s: {e}")
                self._remember_permanent_failure(record)
                self._update_record_status(new_status='failed', record_id=record.id)
            finally:
                # Clean up file
                try:
                    if os.path.exists(file_path):
                        os.remove(file_path)
                except Exception as e_clean:
                    logging.warning(f"Could not clean up {file_path}: {e_clean}")

    def _process_batch_with_mineru(self, record_batch, file_paths):
        """Process using MinerU batch processing (original logic)."""
        import json
        import time
        from utils import setup_output_dirs

        if not record_batch or not file_paths:
            return

        if len(record_batch) != len(file_paths):
            logging.error(f"Batch size mismatch: {len(record_batch)} records vs {len(file_paths)} files")
            return

        logging.info(f"=== Starting MinerU batch processing for {len(record_batch)} PDFs ===")
        batch_start_time = time.time()

        try:
            # Prepare batch configurations
            output_dirs = []
            configs = []

            for record, file_path in zip(record_batch, file_paths):
                save_dir = setup_output_dirs(record.hash, self.output_dir)
                output_dirs.append(save_dir)

                config = {
                    'arxiv_id': record.paper_id,
                    'hash': record.hash,
                    'source_id': record.id,
                    'title': record.title,
                    'url': record.url,
                    'text_only': self.text_only,
                    'skip_embedding': self.skip_embedding,
                    'max_image_size': self.max_image_size,
                    'batch_size': self.embedder_internal_batch_size,
                    'max_images': self.max_images,
                    'output_dir': save_dir,
                    'converter_type': self.converter_type,
                    'chunker_type': self.chunker_type,
                    'sentence_chunker_on_gpu': self.sentence_chunker_on_gpu,
                    'persistent_converter': self.persistent_converter,
                    'embedder': self.embedder,
                    'keep_artifacts': self.keep_artifacts,
                    's3_upload_artifacts': self.s3_upload_artifacts,
                    # MinerU batch settings
                    'mineru_backend': self.mineru_backend,
                    'mineru_server_url': self.mineru_server_url,
                    'mineru_parse_method': self.mineru_parse_method,
                    'mineru_lang': self.mineru_lang,
                    'mineru_first_pages': self.mineru_first_pages,
                    'mineru_no_images_output': self.mineru_no_images_output,
                    'mineru_table_enable': self.mineru_table_enable,
                    'mineru_formula_enable': self.mineru_formula_enable,
                }
                configs.append(config)

            # Update all records to 'embedding' status if not in PDF-only mode
            if not self.pdf_only:
                for record in record_batch:
                    self._update_record_status(new_status='embedding', record_id=record.id)

            # Use MinerU batch processing
            logging.info(f"Converting {len(file_paths)} PDFs with MinerU batch processing...")
            conversion_start_time = time.time()

            batch_results = self.persistent_converter.convert_batch(
                pdf_paths=file_paths,
                output_dirs=output_dirs,
                backend=self.mineru_backend,
                server_url=self.mineru_server_url,
                parse_method=self.mineru_parse_method,
                lang=self.mineru_lang,
                start_page_id=0,
                end_page_id=(self.mineru_first_pages - 1) if self.mineru_first_pages else None,
                formula_enable=self.mineru_formula_enable,
                table_enable=self.mineru_table_enable,
                output_images=not self.mineru_no_images_output,
                per_pdf_timeout=self.mineru_conversion_timeout_seconds,
            )
            if getattr(self.persistent_converter, "last_pdf_timeout", False):
                logging.warning(
                    "MinerU batch conversion encountered a per-document timeout; refreshing persistent converter."
                )
                self._reset_persistent_converter()

            conversion_time = time.time() - conversion_start_time
            logging.info(f"MinerU batch conversion completed in {conversion_time:.2f}s")

            # Process each result for embedding and database storage
            successful_count = 0
            failed_count = 0

            for i, (record, config, result) in enumerate(zip(record_batch, configs, batch_results)):
                record_ident = self._format_record_for_log(record)
                try:
                    if not result.success:
                        logging.error(f"Batch conversion failed for {record_ident}: {result.error}")
                        self._remember_permanent_failure(record)
                        self._update_record_status(new_status='failed', record_id=record.id)
                        self.failed_docs_count += 1
                        failed_count += 1
                        continue

                    # Save the markdown and metadata
                    save_dir = output_dirs[i]

                    # Save markdown
                    markdown_filename = os.path.join(save_dir, f"markdown_{self.converter_type}.md")
                    with open(markdown_filename, "w", encoding="utf-8", errors="surrogatepass") as f:
                        # Clean surrogate characters from the markdown content
                        cleaned_markdown = result.markdown.encode('utf-8', errors='ignore').decode('utf-8')
                        f.write(cleaned_markdown)

                    # Save converter metadata
                    meta_path = os.path.join(save_dir, f"{self.converter_type}_converter.json")
                    with open(meta_path, "w", encoding="utf-8") as f:
                        json.dump({
                            "converter": f"{self.converter_type.title()}Converter",
                            "has_images": bool(result.images),
                            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "batch_processed": True
                        }, f, indent=2)

                    if self.skip_embedding or self.pdf_only:
                        # Handle PDF-only or skip embedding modes
                        if self.s3_upload_artifacts and self.s3_uploader:
                            # Add metadata for downstream processing
                            meta = {"source_id": record.id, "title": record.title, "url": record.url}
                            with open(os.path.join(save_dir, "meta.json"), "w") as f:
                                json.dump(meta, f, indent=2)

                            task_id = self._queue_artifact_upload(
                                save_dir,
                                cached_file_path=file_paths[i],
                                on_success=lambda _task, rec_id=record.id: self._update_record_status(new_status='converted', record_id=rec_id),
                                on_failure=lambda _task, rec_id=record.id: self._update_record_status(new_status='failed', record_id=rec_id),
                            )
                            if task_id:
                                logging.info(f"Queued batch result {record.paper_id} for S3 upload: {task_id}")
                            else:
                                logging.warning(f"S3 upload skipped for {record.paper_id}; no task queued.")
                                self._update_record_status(new_status='failed', record_id=record.id)
                        else:
                            self._update_record_status(new_status='converted', record_id=record.id)
                        successful_count += 1
                        continue

                    # Generate embeddings if not skipping
                    if self.embedder:
                        # Create mock OCR response for embedder
                        class OCRPage:
                            def __init__(self, page_num, markdown_content):
                                self.page_num = page_num
                                self.markdown = markdown_content

                        class OCRResponse:
                            def __init__(self, pages_list):
                                self.pages = pages_list

                        from html_tag_converter import HtmlTagConverter
                        html_cleaner = HtmlTagConverter()
                        cleaned_markdown_for_embedding = html_cleaner.clean_html(result.markdown, record.id)
                        ocr_response = OCRResponse([OCRPage(1, cleaned_markdown_for_embedding)])

                        # Generate embeddings
                        embedding, embedding_path = self.embedder.embed(
                            ocr_response,
                            result.images,
                            save_dir,
                            arxiv_id=record.paper_id,
                            converter_type=self.converter_type,
                            use_images=not self.text_only and bool(result.images),
                            batch_size=self.embedder_internal_batch_size,
                            max_image_size=self.max_image_size,
                            max_images=self.max_images,
                            chunker_type=self.chunker_type,
                            sentence_chunker_on_gpu=self.sentence_chunker_on_gpu,
                            keep_artifacts=self.keep_artifacts
                        )

                        content_list = self.embedder.last_content_list

                        if embedding is not None:
                            # Save embeddings to database
                            save_successful = self._save_chunk_embeddings(
                                record.hash, embedding, content_list,
                                config['source_id'], config['title'], config['url']
                            )

                            if save_successful:
                                self._update_record_status(new_status='completed', record_id=record.id)
                                successful_count += 1
                            else:
                                logging.error(f"Failed to save embeddings for {record_ident}")
                                self._remember_permanent_failure(record)
                                self._update_record_status(new_status='failed', record_id=record.id)
                                failed_count += 1
                        else:
                            logging.error(f"Failed to generate embeddings for {record_ident}")
                            self._remember_permanent_failure(record)
                            self._update_record_status(new_status='failed', record_id=record.id)
                            failed_count += 1

                    # Handle S3 upload if configured
                    if self.s3_upload_artifacts and self.s3_uploader:
                        task_id = self._queue_artifact_upload(save_dir, cached_file_path=file_paths[i])
                        if task_id:
                            logging.info(f"Queued batch result {record.paper_id} for S3 upload: {task_id}")
                        else:
                            logging.warning(f"S3 upload skipped for {record.paper_id}; no task queued.")
                    elif not self.keep_artifacts:
                        # Clean up if not keeping artifacts and not uploading
                        if os.path.exists(save_dir) and os.path.isdir(save_dir):
                            shutil.rmtree(save_dir)

                except Exception as e:
                    logging.exception(f"Error processing batch result for {record_ident}: {e}")
                    self._remember_permanent_failure(record)
                    self._update_record_status(new_status='failed', record_id=record.id)
                    failed_count += 1

            batch_total_time = time.time() - batch_start_time

            # Performance metrics
            docs_per_second = len(record_batch) / batch_total_time if batch_total_time > 0 else 0

            logging.info(f"=== MinerU batch processing completed ===")
            logging.info(f"Successfully processed: {successful_count}/{len(record_batch)}")
            logging.info(f"Failed: {failed_count}/{len(record_batch)}")
            logging.info(f"Total batch time: {batch_total_time:.2f}s")
            logging.info(f"Conversion time: {conversion_time:.2f}s")
            logging.info(f"Throughput: {docs_per_second:.2f} docs/sec")
            logging.info(f"Average per document: {batch_total_time/len(record_batch):.2f}s")

        except Exception as e:
            logging.exception(f"Error in MinerU batch processing: {e}")
            # Mark all records in this specific failed batch as 'failed'
            logging.error(f"MinerU batch: Marking {len(record_batch)} records from failed batch as 'failed' in DB.")
            for record_in_failed_batch in record_batch:
                self._update_record_status(new_status='failed', record_id=record_in_failed_batch.id)
        finally:
            # Clean up files
            logging.debug(f"MinerU batch: Cleaning up {len(file_paths)} files for the processed batch.")
            for file_path in file_paths:
                try:
                    if os.path.exists(file_path):
                        os.remove(file_path)
                        logging.debug(f"Cleaned up: {file_path}")
                except Exception as e_clean:
                    logging.warning(f"Could not clean up {file_path}: {e_clean}")

    def _init_db(self, db_url_obj: Optional[URL]):
        """Initializes the database engine and session for the ArxivManager."""
        if not db_url_obj:
            self.engine = None
            self.Session = None
            self.using_db = False
            self.node_id = None
            logging.info("Database URL not provided. Database operations disabled for ArxivManager.")
        else:
            try:
                self.engine = create_db_engine(db_url_obj)
                self.Session = sessionmaker(bind=self.engine)
                self.using_db = True
                self.node_id = self.get_or_create_node_record()
                logging.info(f"ArxivManager database connection initialized. Using DB: {self.using_db}")
            except Exception as e:
                logging.exception(f"Failed to initialize database for ArxivManager: {e}")
                self.engine = None
                self.Session = None
                self.using_db = False
                self.node_id = None

        # Initialize BackgroundS3Uploader instead of direct S3 client
        self.s3_uploader = None
        self.bucket = None  # Initialize bucket to None
        self.upload_bucket = None  # Initialize upload_bucket to None
        if self.use_s3 or self.s3_upload_artifacts or (self.source == 's3'):
            self.s3_config_mgr = S3ConfigManager()
            # Set default service, will be overridden if specific service is specified
            self.s3_service = 's3'

            # If we have S3 downloads, use that service
            if hasattr(self, 's3_download_service') and self.s3_download_service:
                self.s3_service = self.s3_download_service

            if self.s3_upload_artifacts:
                if '://' in self.s3_upload_artifacts:
                    self.s3_service, self.upload_bucket, self.s3_upload_artifacts = parse_s3_uri(self.s3_upload_artifacts)
                    self.bucket = self.upload_bucket  # Set bucket for compatibility
                else:
                    raise ValueError("--s3_upload_artifacts must be a full URI like service://bucket/prefix/")

            import multiprocessing
            s3_workers = self.s3_upload_workers if self.s3_upload_workers is not None else min(16, multiprocessing.cpu_count())
            # Adjust queue size based on workload type unless explicitly set
            if self.s3_upload_queue_size is not None:
                max_queue_size = self.s3_upload_queue_size
            else:
                if self.thumbnails_only:
                    # Thumbnails generate many small files, need larger queue
                    max_queue_size = 5000
                    # default workers slightly lower to match typical I/O
                    s3_workers = min(s3_workers, 12)
                    logging.info(f"Thumbnails-only mode: Using {s3_workers} S3 workers with queue size {max_queue_size}")
                else:
                    # Regular mode: fewer, larger files
                    max_queue_size = 500

            if self.upload_bucket:  # Only initialize S3 uploader if upload bucket is specified
                self.s3_uploader = BackgroundS3Uploader(
                    endpoint_url=self.s3_config_mgr.get_config(self.s3_service)['endpoint'],
                    bucket=self.upload_bucket,
                    aws_access_key_id=self.s3_config_mgr.get_config(self.s3_service)['access_key_id'],
                    aws_secret_access_key=self.s3_config_mgr.get_config(self.s3_service)['secret_access_key'],
                    num_workers=s3_workers,
                    max_queue_size=max_queue_size,
                    failure_threshold=3,
                    failure_timeout_minutes=5,
                    upload_timeout_seconds=(self.s3_upload_timeout_seconds if self.s3_upload_timeout_seconds is not None else 120),
                    auto_create_bucket=self.s3_auto_create_bucket
                )

        if self.using_db and self.node_id:
            self.start_heartbeat_thread(self.heartbeat_interval)

            # Create S3 client with proxy support if needed
            self._create_s3_client()
        else:
            self.s3_client = None

    def _create_s3_client(self):
        self.s3_client = self.s3_config_mgr.get_client(self.s3_service)
        self.download_client = self.s3_client  # Alias for download operations
        logging.info("S3 client created.")

    @staticmethod
    def directory_cleanup_callback(task, success):
        """
        Cleanup callback that deletes the source tar file, the processed directory,
        and the original cached file after successful upload.

        Args:
            task: The upload task containing information about the upload.
            success: Whether the upload was successful.
        """
        # First, let BackgroundS3Uploader's default_tar_cleanup handle the tar file
        BackgroundS3Uploader.default_tar_cleanup(task, success)
        ArxivManager._cleanup_processed_artifacts(task, success)

    @staticmethod
    def markdown_cleanup_callback(task, success):
        """
        Cleanup callback for markdown uploads. Removes processed directories/cache on success.
        """
        ArxivManager._cleanup_processed_artifacts(task, success)

    @staticmethod
    def _cleanup_processed_artifacts(task, success):
        """
        Shared cleanup logic for uploaded artifacts. Removes processed directories and cached files.
        """
        if not success:
            logging.warning(f"Upload failed for task {task.get('id', 'unknown')}. Keeping original processed directory: {task.get('original_directory_path')}")
            original_cached_file_path = task.get('original_cached_file_path')
            if original_cached_file_path:
                logging.warning(f"Upload failed, also keeping original cached file: {original_cached_file_path}")
            return

        if task.get('keep_artifacts'):
            logging.info("keep_artifacts enabled; skipping cleanup of processed directory and cache.")
            return

        processed_directory_path = task.get('original_directory_path')
        if processed_directory_path:
            if os.path.isdir(processed_directory_path):
                try:
                    logging.info(f"Removing processed directory after successful upload: {processed_directory_path}")
                    shutil.rmtree(processed_directory_path)
                    logging.info(f"Successfully removed processed directory: {processed_directory_path}")
                except Exception as e:
                    logging.error(f"Failed to remove processed directory {processed_directory_path}: {str(e)}")
            else:
                logging.warning(f"Processed directory path provided but not a directory or does not exist: {processed_directory_path}. Skipping its deletion.")
        else:
            logging.debug("No 'original_directory_path' in task, skipping processed directory cleanup.")

        cached_item_path_to_delete = task.get('original_cached_file_path')
        if cached_item_path_to_delete:
            if os.path.isdir(cached_item_path_to_delete):
                try:
                    logging.info(f"Removing original cached directory after successful upload: {cached_item_path_to_delete}")
                    shutil.rmtree(cached_item_path_to_delete)
                    logging.info(f"Successfully removed original cached directory: {cached_item_path_to_delete}")
                except Exception as e:
                    logging.error(f"Failed to remove original cached directory {cached_item_path_to_delete}: {str(e)}")
            elif os.path.isfile(cached_item_path_to_delete):
                try:
                    logging.info(f"Removing original cached file after successful upload: {cached_item_path_to_delete}")
                    os.remove(cached_item_path_to_delete)
                    logging.info(f"Successfully removed original cached file: {cached_item_path_to_delete}")
                except Exception as e:
                    logging.error(f"Failed to remove original cached file {cached_item_path_to_delete}: {str(e)}")
            else:
                logging.warning(f"Original cached item path '{cached_item_path_to_delete}' is not a file or directory, or does not exist. Skipping its deletion.")
        else:
            logging.debug("No 'original_cached_file_path' in task, skipping original cached item cleanup.")

    @staticmethod
    def _find_markdown_file(save_dir: str) -> Optional[str]:
        """
        Locate the primary markdown file in the given artifact directory.
        """
        patterns = [
            os.path.join(save_dir, "markdown_*.md"),
            os.path.join(save_dir, "*.md"),
        ]
        for pattern in patterns:
            matches = sorted(glob.glob(pattern))
            if matches:
                return matches[0]
        return None

    @staticmethod
    def _compose_cleanup_callback(
        base_cleanup: Optional[Callable[[Dict[str, Any], bool], None]] = None,
        post_callback: Optional[Callable[[Dict[str, Any], bool], None]] = None,
    ) -> Optional[Callable[[Dict[str, Any], bool], None]]:
        """
        Combine the base cleanup (tar/markdown cleanup) with optional post-callback logic (e.g., status updates).
        """
        if base_cleanup is None and post_callback is None:
            return None

        def composed(task: Dict[str, Any], success: bool) -> None:
            if base_cleanup:
                try:
                    base_cleanup(task, success)
                except Exception as e:
                    logging.error(f"Error during base cleanup: {e}")
            if post_callback:
                try:
                    post_callback(task, success)
                except Exception as e:
                    logging.error(f"Error during post-upload callback: {e}")

        return composed

    @staticmethod
    def _build_status_callback(
        on_success: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_failure: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Optional[Callable[[Dict[str, Any], bool], None]]:
        """
        Build a callback that applies status updates after upload success or failure.
        """
        if not on_success and not on_failure:
            return None

        def callback(task: Dict[str, Any], success: bool) -> None:
            if success:
                if on_success:
                    on_success(task)
            else:
                if on_failure:
                    on_failure(task)

        return callback

    def _queue_artifact_upload(
        self,
        save_dir: str,
        cached_file_path: Optional[str] = None,
        on_success: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_failure: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Optional[str]:
        """
        Queue the processed artifacts for upload according to the configured format.
        """
        if not self.s3_upload_artifacts or not self.s3_uploader:
            return None

        base_name = os.path.basename(save_dir.rstrip(os.sep))
        cleanup_callback = None
        if not self.keep_artifacts:
            cleanup_callback = (
                self.directory_cleanup_callback
                if self.s3_upload_format == "tar"
                else self.markdown_cleanup_callback
            )

        common_kwargs = {
            'original_directory_path': save_dir,
            'original_cached_file_path': cached_file_path,
            'keep_artifacts': self.keep_artifacts,
        }

        # Compose cleanup with optional status updates
        status_callback = self._build_status_callback(on_success, on_failure)
        final_cleanup = self._compose_cleanup_callback(cleanup_callback, status_callback)

        if self.s3_upload_format == "tar":
            key = f'{self.s3_upload_artifacts}/{base_name}.tar'
            return self.s3_uploader.queue_upload(
                key=key,
                directory_path=save_dir,
                cleanup_callback=final_cleanup,
                **common_kwargs,
            )

        if self.s3_upload_format == "markdown":
            markdown_path = self._find_markdown_file(save_dir)
            if not markdown_path:
                logging.error(f"No markdown file found in {save_dir}; skipping S3 upload.")
                return None
            key = f'{self.s3_upload_artifacts}/{base_name}.md'
            metadata_args = {
                'ContentType': 'text/markdown; charset=utf-8',
                'Metadata': {
                    'source_filename': os.path.basename(markdown_path),
                },
            }
            converter_meta = getattr(self, "converter_type", None)
            if converter_meta:
                metadata_args['Metadata']['converter_type'] = str(converter_meta)
            return self.s3_uploader.queue_upload(
                key=key,
                file_path=markdown_path,
                cleanup_callback=final_cleanup,
                extra_args=metadata_args,
                **common_kwargs,
            )

        logging.error(f"Unknown s3_upload_format '{self.s3_upload_format}'. Skipping upload.")
        return None
    def get_or_create_node_record(self):
        if not self.using_db:
            return None

        node_info = get_node_info()
        identifier = node_info['node_identifier']
        logging.info(f"Registering/Updating node: {identifier}")

        session = self.Session()
        try:
            node = session.query(TsProcessingNode).filter_by(node_identifier=identifier).first()

            if node:
                logging.info(f"Found existing node record (ID: {node.id}). Updating last_seen_at.")
                node.gpu_model = node_info.get('gpu_model')
                node.cpu_info = node_info.get('cpu_info')
                node.os_info = node_info.get('os_info')
                node.python_version = node_info.get('python_version')
                # Reset first_seen_at to mark start of current session
                node.first_seen_at = func.now()
                session.commit()
                return node.id
            else:
                logging.info("Creating new node record.")
                new_node = TsProcessingNode(
                    node_identifier=identifier,
                    hostname=node_info.get('hostname'),
                    gpu_model=node_info.get('gpu_model'),
                    cpu_info=node_info.get('cpu_info'),
                    os_info=node_info.get('os_info'),
                    python_version=node_info.get('python_version'),
                )
                session.add(new_node)
                session.commit()
                logging.info(f"Created new node record with ID: {new_node.id}")
                return new_node.id
        except Exception as e:
            session.rollback()
            logging.error(f"Error getting or creating node record: {e}")
            return None
        finally:
            session.close()

    def _status_for_current_mode(self, status: str) -> str:
        """
        Returns the status string that should be written based on current MinerU mode.
        When only a subset of pages are processed (e.g., --first_pages 3), statuses such
        as 'converted'/'completed' are suffixed with that page count (converted3/completed3).
        """
        if status in {"converted", "completed"} and self._status_suffix:
            return f"{status}{self._status_suffix}"
        return status

    def _converted_status_value(self) -> str:
        return self._status_for_current_mode("converted")

    def _completed_status_value(self) -> str:
        return self._status_for_current_mode("completed")

    @staticmethod
    def _status_matches_variant(status: str, base_status: str) -> bool:
        """
        Checks if a status string corresponds to the given base status, allowing for numeric suffixes.
        Example: converted3 -> converted.
        """
        if status == base_status:
            return True
        if status.startswith(base_status):
            suffix = status[len(base_status):]
            return suffix.isdigit()
        return False

    def _update_record_status(self, new_status: str, record_id: int = None, hash_id: str = None) -> bool:
        if not self.using_db:
            logging.warning("Database not configured, cannot update record status.")
            return False
        if record_id is None and hash_id is None:
            logging.error("Error: Must provide either record_id or hash_id to update status.")
            return False
        if record_id is not None and hash_id is not None:
            logging.warning("Warning: Both record_id and hash_id provided. Using record_id.")
            hash_id = None

        session = self.Session()
        identifier_desc = f"record ID {record_id}" if record_id is not None else f"hash {hash_id}"
        try:
            target_status = self._status_for_current_mode(new_status)
            if record_id is not None:
                logging.info(f"Attempting to update status for {identifier_desc} to '{target_status}'")
                record = session.get(TsArxiv, record_id)
            else:
                logging.info(f"Attempting to update status for {identifier_desc} to '{target_status}'")
                record = session.query(TsArxiv).filter(TsArxiv.hash == hash_id).first()

            if record:
                logging.info(f"Found record {record.paper_id} ({identifier_desc}) with current status: {record.processing_status}")
                allowed_transitions = {
                    'processing': ['embedding', 'converted', 'converted3', 'failed'],
                    'embedding': ['completed', 'completed3', 'failed'],
                }
                current_status = record.processing_status
                if target_status != current_status:
                    record.processing_status = target_status
                    session.commit()
                    logging.info(f"✓ Status for record {record.paper_id} ({identifier_desc}) updated to '{target_status}'.")
                    return True
                else:
                    logging.info(f"Record {record.paper_id} ({identifier_desc}) already has status '{target_status}'. No update needed.")
                    return True
            else:
                logging.warning(f"Warning: Could not find record with {identifier_desc} to update status.")
                return False
        except Exception as db_e:
            session.rollback()
            logging.exception(f"Error updating status for {identifier_desc} to '{target_status}': {db_e}")
            return False
        finally:
            session.close()

    def send_heartbeat(self):
        """Send a heartbeat to update the last_seen_at timestamp for this node."""
        if not self.using_db or not self.node_id:
            return False

        session = self.Session()
        try:
            node = session.query(TsProcessingNode).filter_by(id=self.node_id).first()
            if node:
                # Even though there's a trigger, explicitly update last_seen_at
                node.last_seen_at = func.now()
                session.commit()
                return True
        except Exception as e:
            session.rollback()
            logging.error(f"Error sending heartbeat: {e}")
        finally:
            session.close()

        return False

    def start_heartbeat_thread(self, interval_seconds=60):
        """Start a background thread to send periodic heartbeats."""
        if not self.using_db or not self.node_id:
            logging.info("Heartbeat disabled: database not configured or node not registered")
            return

        self.heartbeat_running = True
        self.heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop,
            args=(interval_seconds,),
            daemon=True,
            name="HeartbeatThread"
        )
        self.heartbeat_thread.start()
        logging.info(f"Heartbeat thread started, interval: {interval_seconds} seconds")

    def _heartbeat_loop(self, interval_seconds):
        """Background loop that sends heartbeats at regular intervals."""
        logging.info(f"Heartbeat loop started with {interval_seconds} second interval")
        while self.heartbeat_running:
            db_heartbeat_success = False
            try:
                # Always perform the standard DB node heartbeat
                db_heartbeat_success = self.send_heartbeat()

                # Only log detailed pipeline status if we're actually using the conversion pipeline
                if self.using_conversion_pipeline:
                    # Gather queue and task stats for pipeline summary
                    db_buffer_qsize = self.db_record_buffer.qsize() if hasattr(self, 'db_record_buffer') else 'N/A'
                    db_buffer_max = self.db_record_buffer_maxsize if hasattr(self, 'db_record_buffer_maxsize') else 'N/A'

                    active_dl_tasks = 'N/A'
                    if hasattr(self, 'active_download_futures_list'):
                        try:
                            # Count futures that are not yet done
                            active_dl_tasks = sum(1 for f in self.active_download_futures_list if not f.done())
                        except Exception as e_ftl:
                            logging.debug(f"Heartbeat: Minor error counting active_download_futures_list: {e_ftl}")
                            active_dl_tasks = 'Error'

                    dl_queue_qsize = self.download_queue.qsize() if hasattr(self, 'download_queue') else 'N/A'
                    dl_queue_max = self.download_queue.maxsize if hasattr(self, 'download_queue') else 'N/A'

                    pdf_consumer_active = False
                    if hasattr(self, 'pdf_processing_consumer_thread_ref') and self.pdf_processing_consumer_thread_ref:
                        pdf_consumer_active = self.pdf_processing_consumer_thread_ref.is_alive()

                    s3_queue_size = self.s3_uploader.get_queue_size() if self.s3_uploader else 'N/A'
                    s3_active_workers = self.s3_uploader.get_active_worker_count() if self.s3_uploader else 'N/A'

                    # Log the detailed pipeline status summary
                    pipeline_summary_msg = (
                        f"PIPELINE STATUS: DB Fetch Buf: {db_buffer_qsize}/{db_buffer_max} | "
                        f"Active DL Tasks: {active_dl_tasks} | "
                        f"DL Output Q: {dl_queue_qsize}/{dl_queue_max} | "
                        f"PDF Consumer: {'Active' if pdf_consumer_active else 'Inactive'} | "
                        f"Processed: {self.processed_docs_count} | Failed: {self.failed_docs_count}"
                    )
                    logging.info(pipeline_summary_msg)

                    # Log the detailed heartbeat message
                    detailed_heartbeat_msg = (
                        f"HEARTBEAT_DETAIL: DB Node Update: {'OK' if db_heartbeat_success else 'FAIL'} | "
                        f"S3 Q: {s3_queue_size} | S3 Workers: {s3_active_workers}"
                    )
                    logging.debug(detailed_heartbeat_msg)
                else:
                    # For non-pipeline operations, just log a simple heartbeat
                    s3_queue_size = self.s3_uploader.get_queue_size() if self.s3_uploader else 'N/A'
                    s3_active_workers = self.s3_uploader.get_active_worker_count() if self.s3_uploader else 'N/A'

                    simple_heartbeat_msg = (
                        f"HEARTBEAT: DB Node Update: {'OK' if db_heartbeat_success else 'FAIL'}"
                    )
                    if self.s3_uploader and (s3_queue_size != 'N/A' or s3_active_workers != 'N/A'):
                        simple_heartbeat_msg += f" | S3 Q: {s3_queue_size} | S3 Workers: {s3_active_workers}"

                    logging.debug(simple_heartbeat_msg)  # Use debug level for simple heartbeat

            except Exception as e:
                logging.error(f"Error in heartbeat loop: {e}")

            # Check self.heartbeat_running multiple times during sleep for faster shutdown
            sleep_chunk = 5 # Sleep in 5s chunks
            slept_time = 0
            while slept_time < interval_seconds and self.heartbeat_running:
                time.sleep(min(sleep_chunk, interval_seconds - slept_time))
                slept_time += sleep_chunk

        logging.info("Heartbeat loop terminated")

    def _save_chunk_embeddings(self, hash_id: str, embeddings: list | torch.Tensor, content_list: list, source_id: int, title: str, url: str) -> bool:
        if not self.using_db:
            logging.warning("Database not configured, cannot save embeddings.")
            return False
        if not self.embedder:
            logging.error("Embedder not initialized, cannot determine model ID for saving embeddings.")
            return False
        if embeddings is None:
            logging.warning("No embeddings provided to save.")
            return False
        if source_id is None:
            logging.error(f"Error: source_id is None for hash {hash_id}")
            return False

        embed_list = embeddings if isinstance(embeddings, list) else [embeddings]

        if not content_list or len(embed_list) != len(content_list):
            logging.error(f"ERROR: Mismatch between embeddings ({len(embed_list)}) and content items ({len(content_list) if content_list else 0}).")
            return False

        # Determine tables and dimensions based on embedder type
        if isinstance(self.embedder, JinaEmbeddingsV3Embedding):
            raise NotImplementedError  # Jina v3 embeddings for content other than the abstract is not implemented
            #TextTable = TsArxivEmbedTextJinav3
            expected_text_dim = 1024
            logging.info("Using Jina V3 embeddings: ts_arxiv_embed_text_jinav3 table with 1024 dimensions")
            # Jina V3 doesn't support images, so we won't use image table
            ImageTable = None
            expected_image_dim = None
        else:
            TextTable = TsArxivEmbedText
            ImageTable = TsArxivEmbedImage
            expected_text_dim = 768
            expected_image_dim = 1152
            logging.info("Using standard embeddings: ts_arxiv_embed_text table with 768 dimensions")

        logging.info(f"Saving {len(embed_list)} chunk embeddings for hash: {hash_id}")
        session = self.Session()
        try:
            # Clear existing embeddings for this source_id
            logging.info(f"Clearing existing embeddings for source_id: {source_id}")
            session.execute(
                text(f'DELETE FROM "{TextTable.__table__.name}" WHERE source_id = :source_id'),
                {"source_id": source_id}
            )
            if ImageTable:
                session.execute(
                    text(f'DELETE FROM "{ImageTable.__table__.name}" WHERE source_id = :source_id'),
                    {"source_id": source_id}
                )

            text_count = 0
            image_count = 0

            for idx, (emb, content) in enumerate(zip(embed_list, content_list)):
                content_type = content.get("type", "unknown")
                logging.debug(f"Item {idx}: Processing {content_type} content")

                if content_type == "text":
                    chunk_index = text_count
                    text_count += 1
                    chunk_text = sanitize(content.get("text", ""))
                    orig_size = len(chunk_text)
                    vector = emb.cpu().tolist()

                    if len(vector) != expected_text_dim:
                        logging.warning(f"Warning: Text embedding has unexpected dimension {len(vector)} != {expected_text_dim}")
                        continue

                    model_id = self.embedder.get_model_id_for_content(content_type)
                    new_embed = TextTable(
                        source_id=source_id,
                        title=title,
                        url=url,
                        content_type=content_type,
                        chunk_index=chunk_index,
                        chunk_text=chunk_text,
                        vector=vector,
                        model=model_id,
                        app_version=self.app_version,
                        original_size=orig_size,
                        hash=hash_id
                    )
                    session.add(new_embed)
                    logging.debug(f"Item {idx}: Added text embedding (chunk {chunk_index}, version {self.app_version})")

                elif content_type == "image":
                    if isinstance(self.embedder, JinaEmbeddingsV3Embedding):
                        logging.warning(f"Item {idx}: Jina V3 doesn't support image embeddings, skipping image content")
                        continue
                    chunk_index = image_count
                    image_count += 1
                    img_path = content.get("image_path", "")
                    chunk_text = os.path.basename(img_path) if img_path else ""
                    try:
                        if img_path and os.path.exists(img_path):
                            img = Image.open(img_path)
                            orig_size = img.width * img.height
                        else:
                            orig_size = 0
                    except Exception as img_e:
                        orig_size = 0
                        logging.warning(f"Image chunk {chunk_index}: Failed to open image '{img_path}', Size set to 0. Error: {img_e}")
                    # Convert PyTorch tensor to NumPy array for halfvec
                    vector = emb.cpu().tolist()
                    if len(vector) != 1152:
                        logging.warning(f"Warning: Image embedding has unexpected dimension {len(vector)} != 1152")
                        continue
                    model_id = self.embedder.get_model_id_for_content(content_type)
                    new_embed = TsArxivEmbedImage(
                        source_id=source_id,
                        title=title,
                        url=url,
                        content_type=content_type,
                        chunk_index=chunk_index,
                        chunk_text=chunk_text,
                        vector=vector,
                        model=model_id,
                        app_version=self.app_version,
                        original_size=orig_size,
                        hash=hash_id
                    )
                    session.add(new_embed)
                    logging.debug(f"Item {idx}: Added image embedding (chunk {chunk_index}, version {self.app_version})")
                else:
                    logging.warning(f"Item {idx}: Unknown content type '{content_type}', skipping")
                    continue

            session.commit()
            logging.info(f"Database commit successful: {text_count} text, {image_count} image embeddings saved for {hash_id} with app version {self.app_version}")
            return True
        except Exception as e:
            session.rollback()
            logging.exception(f"Database error saving embeddings for {hash_id}: {str(e)} - Rolling back changes")
            return False
        finally:
            session.close()

    def _batched_in_query(self, session, model, field, values):
        from itertools import islice
        _CHUNK = 1_000
        it = iter(values)
        while True:
            batch = list(islice(it, _CHUNK))
            if not batch:
                break
            for (row_id,) in (session.query(model.id).filter(field.in_(batch))):
                yield row_id

    def get_unprocessed_records(self, total_limit=None):
        if not self.using_db:
            logging.warning("Database access disabled, cannot fetch records.")
            return

        submitted_count = 0
        remaining = total_limit if total_limit else float('inf')

        cutoff_dt = None
        if self.max_processing_started_age_hours is not None:
            cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=self.max_processing_started_age_hours)
            logging.info(
                "Applying processing_started_at filter for converted MedPub records: >= %s (<= %.2f hours old)",
                cutoff_dt.isoformat(),
                self.max_processing_started_age_hours,
            )

        while remaining > 0:
            batch_size = min(self.db_fetch_batch_size, remaining)
            session = self.Session()
            records_to_process = []
            try:
                with session.begin():
                    query = session.query(TsArxiv)\
                        .filter(TsArxiv.processing_status == 'pending')

                    if self.category_filter:
                        logging.info(f"Applying category filter: {self.category_filter}")
                        query = query.filter(TsArxiv.categories_flat.contains([self.category_filter]))

                    if self.priority_mode:
                        logging.info("Applying priority filter: priority < 500")
                        query = query.filter(TsArxiv.priority < 500)

                    if self.min_citation_count is not None:
                        logging.info(f"Applying citation filter: citation_count >= {self.min_citation_count}")
                        query = query.filter(TsArxiv.citation_count >= self.min_citation_count)

                    query = query.limit(batch_size).with_for_update(skip_locked=True)

                    locked_records = query.all()

                    if not locked_records:
                        logging.info("No more pending records found.")
                        break

                    logging.info(f"Locked {len(locked_records)} records for processing.")
                    current_time = func.now()

                    for record in locked_records:
                        record.processing_status = 'processing'
                        record.processing_started_at = current_time
                        record.processing_node_id = self.node_id
                        logging.info(f"Updating record {record.paper_id} to 'processing'")
                        records_to_process.append(record)
                    logging.info("Committing transaction for batch...")
                logging.info(f"Batch committed: {len(records_to_process)} records updated to 'processing'")

                for record in records_to_process:
                    yield record
                    submitted_count += 1
                    remaining -= 1
                    if remaining <= 0:
                        break

                logging.info(f"Submitted {submitted_count} records so far...")

                if len(locked_records) < batch_size and total_limit is None:
                     logging.info("Submitted fewer records than batch size, likely end of queue or contention.")
                     break

            except Exception as e:
                logging.error(f"Error submitting or updating records: {e}")
                break
            finally:
                session.close()

        logging.info(f"Finished submitting records. Total submitted in this run: {submitted_count}")

    def get_records_from_database(self, total_limit=None, min_id=None, max_id=None):
        """Get records from database for thumbnail generation, ignoring processing status."""
        if not self.using_db:
            logging.warning("Database access disabled, cannot fetch records.")
            return []

        records = []
        remaining = total_limit if total_limit else float('inf')

        session = self.Session()
        try:
            with session.begin():
                query = session.query(TsArxiv)

                if self.category_filter:
                    logging.info(f"Applying category filter: {self.category_filter}")
                    query = query.filter(TsArxiv.categories_flat.contains([self.category_filter]))

                if self.priority_mode:
                    logging.info("Applying priority filter: priority < 500")
                    query = query.filter(TsArxiv.priority < 500)

                if self.min_citation_count is not None:
                    logging.info(f"Applying citation filter: citation_count >= {self.min_citation_count}")
                    query = query.filter(TsArxiv.citation_count >= self.min_citation_count)

                if min_id is not None:
                    logging.info(f"Applying minimum ID filter: id >= {min_id}")
                    query = query.filter(TsArxiv.id >= min_id)

                if max_id is not None:
                    logging.info(f"Applying maximum ID filter: id <= {max_id}")
                    query = query.filter(TsArxiv.id <= max_id)

                # Ensure predictable ordering for consistent processing
                query = query.order_by(TsArxiv.id)

                if total_limit:
                    query = query.limit(total_limit)

                db_records = query.all()

                # Create record copies with just the attributes we need
                class RecordCopy:
                    def __init__(self, original):
                        self.paper_id = original.paper_id
                        self.hash = original.hash
                        self.id = original.id
                        self.title = original.title
                        self.url = original.url

                records = [RecordCopy(db_record) for db_record in db_records]
                logging.info(f"Retrieved {len(records)} records from database for thumbnail generation")

        except Exception as e:
            logging.error(f"Error retrieving records from database: {e}")
        finally:
            session.close()

        return records

    def _log_abstract_embedding_state(self):
        if not getattr(self, '_abstract_embed_log_printed', False):
            state_str = "ENABLED" if self.embed_abstracts else "DISABLED"
            banner = (
                "\n============================\n"
                f" ABSTRACT EMBEDDING {state_str}\n"
                "============================"
            )
            logging.info(banner)
            self._abstract_embed_log_printed = True

        if not getattr(self, '_chunk_embed_log_printed', False):
            state_str = "DISABLED" if self.skip_chunk_embeddings else "ENABLED"
            banner = (
                "\n============================\n"
                f" CHUNK EMBEDDING {state_str}\n"
                "============================"
            )
            logging.info(banner)
            self._chunk_embed_log_printed = True

    def start_processing(self, max_session_records=None): # Renamed batch_size
        self.using_conversion_pipeline = True

        self._log_abstract_embedding_state()

        # Loop continuously until no more records are found
        while True:
            logging.info(f"\n=== Starting new batch of up to {max_session_records} records ===")

            # Create a list to store our records
            records_to_process = []

            # Get SQLAlchemy record objects and copy the needed attributes
            for db_record in self.get_unprocessed_records(total_limit=max_session_records):
                # Create a record copy with just the attributes we need
                class RecordCopy:
                    def __init__(self, original):
                        self.paper_id = original.paper_id
                        self.hash = original.hash
                        self.id = original.id
                        self.title = original.title
                        self.url = original.url

                records_to_process.append(RecordCopy(db_record))

            # If no records were found in this iteration, we're done
            if not records_to_process:
                logging.info("No more pending records available. Exiting.")
                break

            # Create a new PDFManager for each batch
            pdf_manager = PDFManager(
                s3_client=self.s3_client,
                bucket=None,
                cache_dir=self.cache_dir,
                url_throttle_seconds=self.url_throttle_seconds,
                max_download_threads=8
            )

            # Process all records in this batch
            logging.info(f"Processing batch of {len(records_to_process)} records...")
            pdf_manager.start(records_to_process, self.process_downloaded_record)

            logging.info(f"=== Completed batch of {len(records_to_process)} records ===")

    def process_medpub_records(self, max_session_records=50): # Renamed batch_size
        """Process MedPub JATS records from the database."""
        if not self.using_db:
            logging.error("Database access disabled, cannot process MedPub records.")
            return

        self.using_conversion_pipeline = True

        # Ensure we're using JATS converter for medpub records
        if self.converter_type != 'jats':
            logging.warning(f"Forcing converter type to 'jats' for MedPub processing (was {self.converter_type})")
            self.converter_type = 'jats'

        logging.info(f"Starting MedPub JATS processing from database with batch size {max_session_records}")

        import time
        total_processed = 0
        overall_start_time = time.time()

        while True:
            # Get a batch of records with timing
            batch_start_time = time.time()
            logging.info(f"TIMING: Starting database fetch for batch size {max_session_records}...")
            db_fetch_start = time.time()
            try:
                records_to_process = list(self.get_medpub_records(max_session_records))
            except sqlalchemy_exc.OperationalError as oe:
                db_fetch_time = time.time() - db_fetch_start
                logging.error(f"Database operational error after {db_fetch_time:.2f}s: {oe}. Retrying in 60 seconds...")
                time.sleep(60)  # Wait before retrying
                continue # Continue to the next iteration of the while True loop to retry fetching

            db_fetch_time = time.time() - db_fetch_start
            logging.info(f"TIMING: Database fetch completed in {db_fetch_time:.2f}s, got {len(records_to_process) if records_to_process else 0} records")

            if not records_to_process:
                logging.info("No more MedPub records to process.")
                break

            logging.info(f"=== Processing batch of {len(records_to_process)} MedPub records (DB fetch: {db_fetch_time:.2f}s) ===")

            # Use DocumentManager with optimized settings for JATS processing
            import multiprocessing
            cpu_count = multiprocessing.cpu_count()

            # JATS files involve slow S3 downloads, reduce thread contention
            download_threads = min(6, cpu_count)  # Reduce from 12 to 6 due to slow S3 performance

            # Use CPU-scaled processing for JATS documents (CPU-bound work)
            processing_threads = min(cpu_count, 16)  # Cap at 16 to avoid overwhelming system

            document_manager = PDFManager(  # PDFManager is aliased to DocumentManager
                s3_client=self.s3_client,
                bucket=self.bucket,
                cache_dir=self.cache_dir,
                url_throttle_seconds=self.url_throttle_seconds,
                max_download_threads=download_threads,
                max_processing_threads=processing_threads
            )

            logging.info(f"JATS processing configured with {download_threads} download threads and {processing_threads} processing threads")

            # Process all records in this batch with timing
            processing_start = time.time()
            logging.info(f"Processing batch of {len(records_to_process)} MedPub records...")

            # Reset batch collections for this batch
            self.completed_medpub_records = []
            self.failed_medpub_records = []

            logging.info(f"TIMING: Starting DocumentManager.start() for {len(records_to_process)} records...")
            dm_start = time.time()
            document_manager.start(records_to_process, self.process_downloaded_medpub_record)
            dm_time = time.time() - dm_start
            processing_time = time.time() - processing_start

            logging.info(f"TIMING: DocumentManager.start() completed in {dm_time:.2f}s")

            # Batch update all completed records at once (much faster than individual updates)
            with self.batch_lock:
                completed_count = len(self.completed_medpub_records)
                failed_count = len(self.failed_medpub_records)
                completed_ids = list(self.completed_medpub_records)  # Copy for thread safety
                failed_ids = list(self.failed_medpub_records)

            if completed_count > 0:
                batch_db_start = time.time()
                logging.info(f"Batch updating {completed_count} completed MedPub records...")
                self.batch_update_medpub_status([
                    {'id': record_id, 'processing_status': 'converted'}
                    for record_id in completed_ids
                ])
                batch_db_time = time.time() - batch_db_start
                logging.info(f"TIMING: Batch DB update took {batch_db_time:.2f}s for {completed_count} records ({completed_count/(batch_db_time or 0.001):.1f} records/sec)")

            if failed_count > 0:
                logging.info(f"Batch updating {failed_count} failed MedPub records...")
                self.batch_update_medpub_status([
                    {'id': record_id, 'processing_status': 'failed'}
                    for record_id in failed_ids
                ])

            total_processed += len(records_to_process)
            batch_total_time = time.time() - batch_start_time

            # Calculate throughput metrics
            docs_per_second = len(records_to_process) / batch_total_time if batch_total_time > 0 else 0
            cumulative_time = time.time() - overall_start_time
            cumulative_docs_per_second = total_processed / cumulative_time if cumulative_time > 0 else 0

            logging.info(f"=== Completed batch of {len(records_to_process)} MedPub records ===")
            logging.info(f"PERFORMANCE: Batch time: {batch_total_time:.2f}s, Processing time: {processing_time:.2f}s")
            logging.info(f"PERFORMANCE: Batch throughput: {docs_per_second:.2f} docs/sec, Cumulative: {cumulative_docs_per_second:.2f} docs/sec")
            logging.info(f"PERFORMANCE: Total processed: {total_processed} in {cumulative_time:.2f}s")

        logging.info(f"=== Total MedPub records processed: {total_processed} ===")

    def get_medpub_records(self, batch_size):
        """Get unprocessed MedPub records from the database."""
        if not self.using_db:
            logging.warning("Database access disabled, cannot fetch MedPub records.")
            return

        session = self.Session()
        try:
            with session.begin():
                # Query for pending MedPub records with priority < 500
                query = session.query(TsMedpub)\
                    .filter(TsMedpub.processing_status == 'pending')\
                    .filter(TsMedpub.priority < 500)\
                    .limit(batch_size)\
                    .with_for_update(skip_locked=True)

                locked_records = query.all()

                if not locked_records:
                    logging.info("No pending MedPub records found with priority < 500.")
                    return

                logging.info(f"Locked {len(locked_records)} MedPub records for processing.")
                current_time = func.now()

                # Batch update status and metadata (much faster than individual updates)
                record_ids = [record.id for record in locked_records]
                logging.info(f"Batch updating {len(locked_records)} MedPub records to 'processing'")

                # Use bulk update for better performance
                session.query(TsMedpub).filter(TsMedpub.id.in_(record_ids)).update({
                    'processing_status': 'processing',
                    'processing_started_at': current_time,
                    'processing_node_id': self.node_id
                }, synchronize_session=False)

                logging.info("Committing transaction for MedPub batch...")

            logging.info(f"MedPub batch committed: {len(locked_records)} records updated to 'processing'")

            # Create record copies for processing (avoiding DetachedInstanceError)
            for record in locked_records:
                # Create a simple namespace object with the data we need
                record_copy = type('RecordCopy', (), {
                    'id': record.id,
                    'title': record.title,
                    'abstract': record.abstract,
                    'origin_storage_id_tar': record.origin_storage_id_tar,
                    'processing_status': record.processing_status,
                    'priority': record.priority
                })()
                yield record_copy
        except sqlalchemy_exc.OperationalError: # Handle DB operational errors specifically
            raise # Re-raise to be handled by the caller
        except Exception as e: # Catch other exceptions
            logging.error(f"Error getting MedPub records (will result in empty batch): {e}")
            # For other errors, current behavior is to yield nothing, making the batch appear empty.
        finally:
            session.close()

    def process_downloaded_medpub_record(self, record, document_path):
        """Process a downloaded MedPub JATS document."""
        import time
        start_time = time.time()

        try:
            # Extract the .nxml file from document_path (should be path to .nxml file)
            if not document_path or not os.path.exists(document_path):
                logging.error(f"Invalid document path for MedPub record {record.id}: {document_path}")
                with self.batch_lock:
                    self.failed_medpub_records.append(record.id)
                return

            # Use the record ID as hash for consistency
            hash_id = str(record.id)

            # Process the JATS document
            config = {
                'hash': hash_id,
                'output_dir': self.output_dir,
                'converter_type': 'jats',
                'skip_embedding': self.skip_embedding,
                'arxiv_id': f"medpub_{record.id}",
                'source_id': record.id,
                'title': record.title,
                'url': None,  # MedPub records don't have URLs
                'persistent_converter': self.persistent_converter if hasattr(self, 'persistent_converter') else None,
                'use_images': False,  # JATS typically doesn't have embedded images
                'text_only': True,
                'chunker_type': self.chunker_type,
                'max_image_size': self.max_image_size,
                'batch_size': self.embedder_internal_batch_size, # Use renamed var
                'max_images': self.max_images,
                'sentence_chunker_on_gpu': self.sentence_chunker_on_gpu,
                'keep_artifacts': getattr(self, 'keep_artifacts', False)
            }

            if hasattr(self, 'embedder') and self.embedder is not None:
                config['embedder'] = self.embedder

            logging.info(f"Processing MedPub record {record.id}: {record.title}")

            # Process the document using the same pipeline as arXiv documents
            conversion_start = time.time()
            embedding, embedding_path, content_list, source_id, title, url = process_arxiv_document(
                f"medpub_{record.id}", document_path, config
            )
            conversion_time = time.time() - conversion_start
            logging.info(f"TIMING: Document conversion took {conversion_time:.2f}s for record {record.id}")

            # Handle S3 upload for jats_only mode (similar to pdf_only)
            if self.jats_only and self.s3_upload_artifacts and self.s3_uploader:
                save_dir = os.path.join(self.output_dir, f"artifacts_{hash_id}")
                if os.path.exists(save_dir) and os.path.isdir(save_dir):
                    # Add metadata file for downstream embedding process
                    meta = {"source_id": record.id, "title": record.title, "url": None, "source_type": "medpub"}
                    with open(os.path.join(save_dir, "meta.json"), "w") as f:
                        json.dump(meta, f, indent=2)

                    logging.info(f"Queueing directory {save_dir} for upload to S3")
                    # Check queue status before attempting upload
                    if self.s3_uploader.is_queue_full():
                        logging.warning("S3 upload queue is full, this operation will block until space becomes available")

                    # Queue the directory for background upload
                    s3_queue_start = time.time()
                    try:
                        # For MedPub JATS, document_path is the NXML file.
                        # The directory to delete in .arxivcache is its grandparent.
                        # e.g., .arxivcache/RECORD_ID_extracted/PMC_DIR/file.nxml
                        # We want to delete .arxivcache/RECORD_ID_extracted
                        calculated_path_to_delete = os.path.dirname(os.path.dirname(document_path))

                        # Validate that the path to delete is within the cache directory
                        abs_cache_dir = os.path.abspath(self.cache_dir)
                        abs_path_to_delete = os.path.abspath(calculated_path_to_delete)

                        path_to_delete_in_cache_for_task = None
                        if os.path.commonpath([abs_cache_dir, abs_path_to_delete]) == abs_cache_dir:
                            path_to_delete_in_cache_for_task = calculated_path_to_delete
                        else:
                            logging.warning(
                                f"Validation failed: Path '{calculated_path_to_delete}' is not within "
                                f"cache directory '{self.cache_dir}'. Will not attempt to delete."
                            )

                        task_id = self._queue_artifact_upload(
                            save_dir,
                            cached_file_path=path_to_delete_in_cache_for_task
                        )
                        if not task_id:
                            raise RuntimeError(f"S3 upload task was not queued for {save_dir}")
                        s3_queue_time = time.time() - s3_queue_start
                    except Exception as e:
                        logging.error(f"Failed to queue upload for {save_dir}: {e}")
                        s3_queue_time = time.time() - s3_queue_start
                        # Task failed to queue, but processing can continue
                        # The directory will remain on disk for manual cleanup/retry
                        raise
                    logging.info(f"Queued upload task {task_id} for directory: {save_dir} (queue time: {s3_queue_time:.2f}s)")

                    # Collect for batch database update (much faster than individual updates)
                    logging.info("JATS-only mode: Queuing record for batch 'converted' update")
                    with self.batch_lock:
                        self.completed_medpub_records.append(record.id)
                    processing_time = time.time() - start_time
                    logging.info(f"Successfully processed MedPub record {record.id} in {processing_time:.2f}s")
                    return
                else:
                    logging.warning(f"No artifacts directory found for upload: {save_dir}")
                    logging.error(f"Failed to create artifacts directory: {save_dir}")
                    with self.batch_lock:
                        self.failed_medpub_records.append(record.id)
                    return
            else:
                # Queue as completed for non-S3 upload scenarios
                with self.batch_lock:
                    self.completed_medpub_records.append(record.id)
                processing_time = time.time() - start_time
                logging.info(f"Successfully processed MedPub record {record.id} in {processing_time:.2f}s")

        except Exception as e:
            processing_time = time.time() - start_time
            logging.error(f"Error processing MedPub record {record.id} in {processing_time:.2f}s: {e}")
            with self.batch_lock:
                self.failed_medpub_records.append(record.id)

    def mark_medpub_record_completed(self, record):
        """Mark a MedPub record as completed."""
        session = self.Session()
        try:
            with session.begin():
                # Get the record and update it
                db_record = session.query(TsMedpub).filter(TsMedpub.id == record.id).first()
                if db_record:
                    db_record.processing_status = 'completed'
                    logging.info(f"Marked MedPub record {record.id} as completed")
        except Exception as e:
            logging.error(f"Error marking MedPub record {record.id} as completed: {e}")
        finally:
            session.close()

    def mark_medpub_record_converted(self, record):
        """Mark a MedPub record as converted."""
        session = self.Session()
        try:
            with session.begin():
                # Get the record and update it
                db_record = session.query(TsMedpub).filter(TsMedpub.id == record.id).first()
                if db_record:
                    db_record.processing_status = 'converted'
                    logging.info(f"Marked MedPub record {record.id} as converted")
        except Exception as e:
            logging.error(f"Error marking MedPub record {record.id} as converted: {e}")
        finally:
            session.close()

    def mark_medpub_record_failed(self, record, error_message):
        """Mark a MedPub record as failed."""
        session = self.Session()
        try:
            with session.begin():
                # Get the record and update it
                db_record = session.query(TsMedpub).filter(TsMedpub.id == record.id).first()
                if db_record:
                    db_record.processing_status = 'failed'
                    logging.error(f"Marked MedPub record {record.id} as failed: {error_message}")
        except Exception as e:
            logging.error(f"Error marking MedPub record {record.id} as failed: {e}")
        finally:
            session.close()

    def batch_update_medpub_status(self, record_updates):
        """Batch update MedPub record statuses for better performance.

        Args:
            record_updates: List of dicts with 'id' and 'processing_status' keys
        """
        if not self.using_db or not record_updates:
            return

        session = self.Session()
        try:
            # Use bulk_update_mappings for efficient batch updates
            session.bulk_update_mappings(TsMedpub, record_updates)
            session.commit()
            logging.info(f"Batch updated {len(record_updates)} MedPub records")
        except Exception as e:
            session.rollback()
            logging.error(f"Error in batch update of MedPub records: {e}")
        finally:
            session.close()

    def get_converted_records(self, total_limit=None):
        """Get records that have been converted but not yet embedded."""
        if not self.using_db:
            logging.warning("Database access disabled, cannot fetch converted records.")
            return

        submitted_count = 0
        remaining = total_limit if total_limit else float('inf')

        cutoff_dt = None
        if self.max_processing_started_age_hours is not None:
            cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=self.max_processing_started_age_hours)
            logging.info(
                "Applying processing_started_at filter for converted records: >= %s (<= %.2f hours old)",
                cutoff_dt.isoformat(),
                self.max_processing_started_age_hours,
            )

        while remaining > 0:
            batch_size = min(self.db_fetch_batch_size, remaining)
            session = self.Session()
            records_to_process = []
            try:
                with session.begin():
                    converted_status_value = self._converted_status_value()
                    query = session.query(TsArxiv)\
                        .filter(TsArxiv.processing_status == converted_status_value)

                    if cutoff_dt is not None:
                        query = query.filter(TsArxiv.processing_started_at.isnot(None))\
                                     .filter(TsArxiv.processing_started_at >= cutoff_dt)

                    if self.category_filter:
                        logging.info(f"Applying category filter: {self.category_filter}")
                        query = query.filter(TsArxiv.categories_flat.contains([self.category_filter]))

                    if self.priority_mode:
                        logging.info("Applying priority filter: priority < 500")
                        query = query.filter(TsArxiv.priority < 500)

                    if self.min_citation_count is not None:
                        logging.info(f"Applying citation filter: citation_count >= {self.min_citation_count}")
                        query = query.filter(TsArxiv.citation_count >= self.min_citation_count)

                    query = query.limit(batch_size).with_for_update(skip_locked=True)

                    locked_records = query.all()

                    if not locked_records:
                        logging.info(f"No more records with status '{converted_status_value}' found.")
                        break

                    logging.info(
                        f"Locked {len(locked_records)} records with status '{converted_status_value}' for embedding."
                    )
                    current_time = func.now()

                    for record in locked_records:
                        record.processing_status = 'embedding'
                        record.processing_started_at = current_time
                        record.processing_node_id = self.node_id
                        logging.info(f"Updating record {record.paper_id} to 'embedding'")
                        records_to_process.append(record)
                    logging.info("Committing transaction for batch...")
                logging.info(f"Batch committed: {len(records_to_process)} records updated to 'embedding'")

                for record in records_to_process:
                    yield record
                    submitted_count += 1
                    remaining -= 1
                    if remaining <= 0:
                        break

                logging.info(f"Submitted {submitted_count} records so far...")

                if len(locked_records) < batch_size and total_limit is None:
                    logging.info("Submitted fewer records than batch size, likely end of queue or contention.")
                    break

            except Exception as e:
                logging.error(f"Error submitting or updating records: {e}")
                break
            finally:
                session.close()

        logging.info(f"Finished submitting records. Total submitted in this run: {submitted_count}")

    def get_converted_medpub_records(self, total_limit=None):
        """Get MedPub records that have been converted but not yet embedded."""
        if not self.using_db:
            logging.warning("Database access disabled, cannot fetch converted MedPub records.")
            return

        submitted_count = 0
        remaining = total_limit if total_limit else float('inf')

        while remaining > 0:
            batch_size = min(self.db_fetch_batch_size, remaining)
            session = self.Session()
            records_to_process = []
            try:
                with session.begin():
                    query = session.query(TsMedpub)\
                        .filter(TsMedpub.processing_status == 'converted')\
                        .filter(TsMedpub.priority < 500)

                    if cutoff_dt is not None:
                        query = query.filter(TsMedpub.processing_started_at.isnot(None))\
                                     .filter(TsMedpub.processing_started_at >= cutoff_dt)

                    query = query.limit(batch_size).with_for_update(skip_locked=True)

                    locked_records = query.all()

                    if not locked_records:
                        logging.info("No more converted MedPub records found.")
                        break

                    logging.info(f"Locked {len(locked_records)} converted MedPub records for embedding.")
                    current_time = func.now()

                    for record in locked_records:
                        record.processing_status = 'embedding'
                        record.processing_started_at = current_time
                        record.processing_node_id = self.node_id
                        logging.info(f"Updating MedPub record {record.id} to 'embedding'")
                        records_to_process.append(record)
                    logging.info("Committing transaction for MedPub batch...")
                logging.info(f"MedPub batch committed: {len(records_to_process)} records updated to 'embedding'")

                for record in records_to_process:
                    yield record
                    submitted_count += 1
                    remaining -= 1
                    if remaining <= 0:
                        break

                logging.info(f"Submitted {submitted_count} MedPub records so far...")

                if len(locked_records) < batch_size and total_limit is None:
                    logging.info("Submitted fewer MedPub records than batch size, likely end of queue or contention.")
                    break

            except Exception as e:
                logging.error(f"Error submitting or updating MedPub records: {e}")
                break
            finally:
                session.close()

        logging.info(f"Finished submitting MedPub records. Total submitted in this run: {submitted_count}")

    def _save_medpub_chunk_embeddings(self, hash_id: str, embeddings: list | torch.Tensor, content_list: list, source_id: int, title: str, url: str) -> bool:
        """Save chunk embeddings to the MedPub embeddings table."""
        if not self.using_db:
            logging.warning("Database not configured, cannot save MedPub embeddings.")
            return False
        if not self.embedder:
            logging.error("Embedder not initialized, cannot determine model ID for saving MedPub embeddings.")
            return False
        if embeddings is None:
            logging.warning("No embeddings provided to save.")
            return False
        if source_id is None:
            logging.error(f"Error: source_id is None for MedPub hash {hash_id}")
            return False

        # Use embedder attributes instead of hardcoded dimension checks
        expected_dim = self.embedder.text_embedding_dim
        MedPubTextTable = self.embedder.get_medpub_text_table_class()

        logging.info(f"Using embedder {self.embedder.NAME} for MedPub: {expected_dim} dimensions")

        embed_list = embeddings if isinstance(embeddings, list) else [embeddings]

        if not content_list or len(embed_list) != len(content_list):
            logging.error(f"ERROR: Mismatch between embeddings ({len(embed_list)}) and content items ({len(content_list) if content_list else 0}) for MedPub.")
            return False

        logging.info(f"Saving {len(embed_list)} MedPub chunk embeddings for hash: {hash_id}")
        session = self.Session()
        try:
            # Clear existing embeddings for this source_id
            logging.info(f"Clearing existing MedPub embeddings for source_id: {source_id}")
            session.execute(
                text(f'DELETE FROM "{MedPubTextTable.__table__.name}" WHERE source_id = :source_id'),
                {"source_id": source_id}
            )

            text_count = 0

            for idx, (emb, content) in enumerate(zip(embed_list, content_list)):
                content_type = content.get("type", "unknown")
                logging.debug(f"MedPub Item {idx}: Processing {content_type} content")

                if content_type == "text":
                    chunk_index = text_count
                    text_count += 1
                    chunk_text = sanitize(content.get("text", ""))
                    chunk_category = content.get("chunk_category", None)  # Get category if available
                    preview = chunk_text[:100]
                    orig_size = len(chunk_text)
                    # Convert PyTorch tensor to NumPy array for halfvec
                    vector = emb.cpu().tolist()
                    if len(vector) != expected_dim:
                        logging.warning(f"Warning: MedPub text embedding has unexpected dimension {len(vector)} != {expected_dim}")
                        continue
                    model_id = self.embedder.get_model_id_for_content(content_type)
                    new_embed = MedPubTextTable(
                        source_id=source_id,
                        title=title,
                        url=url,
                        content_type=content_type,
                        chunk_index=chunk_index,
                        chunk_text=chunk_text,
                        vector=vector,
                        model=model_id,
                        app_version=self.app_version,
                        original_size=orig_size,
                        hash=hash_id,
                        chunk_category=chunk_category
                    )
                    session.add(new_embed)
                    logging.debug(f"MedPub Item {idx}: Added text embedding (chunk {chunk_index}, category: {chunk_category}, version {self.app_version})")
                elif content_type == "image":
                    # MedPub/JATS typically doesn't have embedded images, but if they do, skip for now
                    logging.debug(f"MedPub Item {idx}: Skipping image content (not supported for MedPub)")
                    continue
                else:
                    logging.warning(f"Unknown content type for MedPub: {content_type}")

            session.commit()
            logging.info(f"Successfully saved {text_count} MedPub text embeddings for source_id: {source_id}")
            return True

        except Exception as e:
            session.rollback()
            logging.error(f"Error saving MedPub embeddings for source_id {source_id}: {e}")
            return False
        finally:
            session.close()

    def download_and_extract_artifact(self, record):
        """Download and materialize the stored artifact for a given record."""
        if not self.s3_client or not self.bucket or not self.s3_upload_artifacts:
            raise ValueError("S3 client, bucket, and s3_upload_artifacts must be configured")

        base_name = f"artifacts_{record.hash}"
        extract_dir = os.path.join(self.output_dir, base_name)

        if os.path.exists(extract_dir):
            logging.info(f"Cleaning existing extract directory: {extract_dir}")
            shutil.rmtree(extract_dir)
        os.makedirs(extract_dir, exist_ok=True)

        if self.s3_upload_format == "markdown":
            artifact_key = f"{self.s3_upload_artifacts}/{base_name}.md"
            local_md_path = os.path.join(self.cache_dir, f"{base_name}.md")
            metadata: Dict[str, str] = {}

            logging.info(f"Downloading markdown artifact from S3: {artifact_key}")

            def _raise_not_found(err: Exception):
                if isinstance(err, ClientError):
                    error_code = (err.response or {}).get("Error", {}).get("Code")
                    if error_code in ("404", "NoSuchKey", "NotFound"):
                        raise FileNotFoundError(f"Markdown artifact not found in S3 for record {record.hash}") from err
                raise err

            try:
                head = self.s3_client.head_object(Bucket=self.bucket, Key=artifact_key)
                metadata = head.get("Metadata", {}) or {}
            except ClientError as e:
                _raise_not_found(e)

            try:
                self.s3_client.download_file(self.bucket, artifact_key, local_md_path)
            except ClientError as e:
                _raise_not_found(e)
            except Exception as e:
                logging.error(f"Error downloading markdown artifact for record {record.hash}: {e}")
                if os.path.exists(local_md_path):
                    os.remove(local_md_path)
                raise

            source_filename = metadata.get("source_filename") or os.path.basename(local_md_path)
            if not source_filename.lower().endswith(".md"):
                source_filename = f"{source_filename}.md"
            target_path = os.path.join(extract_dir, source_filename)
            shutil.move(local_md_path, target_path)

            converter_type = metadata.get("converter_type")
            if converter_type and not source_filename.startswith("markdown_"):
                inferred_name = f"markdown_{converter_type}.md"
                inferred_path = os.path.join(extract_dir, inferred_name)
                if not os.path.exists(inferred_path):
                    shutil.copyfile(target_path, inferred_path)
                    logging.info(f"Copied markdown to inferred converter filename: {inferred_path}")

            logging.info(f"Markdown artifact successfully downloaded to {extract_dir}")

            if os.path.exists(extract_dir):
                try:
                    logging.info(f"Contents of extract_dir '{extract_dir}' after download for record {record.hash}: {os.listdir(extract_dir)}")
                except Exception as e_list_extract:
                    logging.error(f"Could not list contents of '{extract_dir}' after download for record {record.hash}: {e_list_extract}")
            else:
                logging.warning(f"Extract directory '{extract_dir}' for record {record.hash} does not exist after download attempt.")

            return extract_dir

        # Default TAR workflow
        artifact_key = f'{self.s3_upload_artifacts}/{base_name}.tar'
        local_tar_path = os.path.join(self.cache_dir, f"{base_name}.tar")

        logging.info(f"Downloading artifact tar from S3: {artifact_key}")
        try:
            self.s3_client.download_file(self.bucket, artifact_key, local_tar_path)

            logging.info(f"Extracting tar file to {extract_dir}")
            with tarfile.open(local_tar_path) as tar:
                temp_extract_dir = os.path.join(self.cache_dir, f"temp_extract_{record.hash}")
                if os.path.exists(temp_extract_dir):
                    shutil.rmtree(temp_extract_dir)
                os.makedirs(temp_extract_dir, exist_ok=True)

                tar.extractall(path=temp_extract_dir)

                nested_dir = os.path.join(temp_extract_dir, base_name)
                if os.path.exists(nested_dir) and os.path.isdir(nested_dir):
                    for item in os.listdir(nested_dir):
                        src = os.path.join(nested_dir, item)
                        dst = os.path.join(extract_dir, item)
                        shutil.move(src, dst)
                    logging.info(f"Moved files from nested directory structure to {extract_dir}")
                else:
                    logging.warning(f"Expected nested directory not found: {nested_dir}")
                    for item in os.listdir(temp_extract_dir):
                        src = os.path.join(temp_extract_dir, item)
                        dst = os.path.join(extract_dir, item)
                        shutil.move(src, dst)

                shutil.rmtree(temp_extract_dir)

            logging.info(f"Artifact successfully downloaded and extracted to {extract_dir}")
            os.remove(local_tar_path)

            if os.path.exists(extract_dir):
                try:
                    logging.info(f"Contents of extract_dir '{extract_dir}' after extraction for record {record.hash if record else 'Unknown'}: {os.listdir(extract_dir)}")
                except Exception as e_list_extract:
                    logging.error(f"Could not list contents of '{extract_dir}' after extraction for record {record.hash if record else 'Unknown'}: {e_list_extract}")
            else:
                logging.warning(f"Extract directory '{extract_dir}' for record {record.hash if record else 'Unknown'} does not exist after extraction attempt.")

            return extract_dir
        except Exception as e:
            logging.error(f"Error downloading/extracting artifact for record {record.hash if record else 'Unknown'}: {str(e)}")
            if os.path.exists(local_tar_path):
                os.remove(local_tar_path)
            raise

    def process_converted_records(self, max_session_records=None): # Renamed batch_size
        """Process records that have been converted but not yet embedded."""
        if not self.using_db:
            logging.warning("Database access disabled, cannot process converted records.")
            return

        if self.skip_embedding:
            logging.warning("Embedding is disabled, cannot process converted records.")
            return

        if not self.s3_client or not self.bucket or not self.s3_upload_artifacts:
            logging.error("S3 client, bucket, and s3_upload_artifacts must be configured for embedding-only mode.")
            return

        self.using_conversion_pipeline = True

        self._log_abstract_embedding_state()

        # Loop continuously until no more records are found
        converted_status_value = self._converted_status_value()

        while True:
            logging.info(
                f"\n=== Starting new batch of up to {max_session_records} records with status "
                f"'{converted_status_value}' ==="
            )

            processed_count = 0
            remaining_limit = max_session_records

            for db_record in self.get_converted_records(total_limit=remaining_limit):
                class RecordCopy:
                    def __init__(self, original):
                        self.paper_id = original.paper_id
                        self.hash = original.hash
                        self.id = original.id
                        self.title = original.title
                        self.url = original.url
                        self.source_type = 'arxiv'

                record_copy = RecordCopy(db_record)
                self._process_single_converted_record(record_copy)
                processed_count += 1
                if max_session_records is not None and processed_count >= max_session_records:
                    break

            if max_session_records is not None and processed_count >= max_session_records:
                logging.info(f"Reached max_session_records limit ({max_session_records}).")
                logging.info(
                    f"=== Completed batch of {processed_count} records with status '{converted_status_value}' ==="
                )
                break

            remaining_limit = None if max_session_records is None else max_session_records - processed_count

            for db_record in self.get_converted_medpub_records(total_limit=remaining_limit):
                class RecordCopy:
                    def __init__(self, original):
                        self.paper_id = str(original.id)
                        self.hash = str(original.id)
                        self.id = original.id
                        self.title = original.title
                        self.url = None
                        self.source_type = 'medpub'

                record_copy = RecordCopy(db_record)
                self._process_single_converted_record(record_copy)
                processed_count += 1
                if max_session_records is not None and processed_count >= max_session_records:
                    break

            if processed_count == 0:
                logging.info(f"No more records with status '{converted_status_value}' available. Exiting.")
                break

            logging.info(
                f"=== Completed batch of {processed_count} records with status '{converted_status_value}' ==="
            )
            if max_session_records is not None and processed_count >= max_session_records:
                break

    def _process_single_converted_record(self, record):
        """Process a single record that has been converted but not yet embedded."""
        try:
            logging.info(f"=== Processing converted record {record.paper_id} for embedding ===")

            # Download and extract artifact from S3
            try:
                artifact_dir = self.download_and_extract_artifact(record)
            except FileNotFoundError as e:
                logging.warning(f"Skipping record {record.paper_id}: {str(e)}")
                logging.error(f"Marking record {record.paper_id} as 'failed' due to missing artifact.")
                self._update_record_status(new_status='failed', record_id=record.id)
                return

            # Read metadata from artifact
            meta_path = os.path.join(artifact_dir, "meta.json")
            source_type = getattr(record, 'source_type', 'arxiv')  # Default to arxiv if not specified

            if os.path.isfile(meta_path):
                with open(meta_path) as fh:
                    meta = json.load(fh)
                source_id, title, url = (
                    meta.get("source_id"), meta.get("title"), meta.get("url"))
                source_type = meta.get("source_type", source_type)
            else:
                # Fallback to record data if meta.json not found
                source_id, title, url = record.id, record.title, record.url
                logging.warning(f"Warning: meta.json not found in artifact for record {record.paper_id}, using record data")

            # Find markdown file and determine original converter type
            logging.info(f"Looking for markdown files in: {artifact_dir} for record {record.paper_id} (pattern: markdown_*.md)") # Changed to INFO
            if os.path.exists(artifact_dir):
                try:
                    logging.info(f"Contents of '{artifact_dir}' for record {record.paper_id}: {os.listdir(artifact_dir)}") # Changed to INFO
                except Exception as e_list_record:
                    logging.error(f"Could not list contents of '{artifact_dir}' for record {record.paper_id}: {e_list_record}")
            else:
                logging.warning(f"Artifact directory '{artifact_dir}' for record {record.paper_id} does not exist when trying to find markdown.")

            # Look for markdown files, including JATS full text
            markdown_files = glob.glob(os.path.join(artifact_dir, "markdown_*.md"))
            jats_files = glob.glob(os.path.join(artifact_dir, "jats_full_text.md"))

            all_markdown_files = markdown_files + jats_files
            if not all_markdown_files:
                logging.warning(f"No markdown files found in {artifact_dir} for record {record.paper_id}. Skipping.")
                if source_type == 'medpub':
                    self.mark_medpub_record_failed(record, "No markdown files found")
                else:
                    self._update_record_status(new_status='failed', record_id=record.id)
                return
            main_markdown_file = all_markdown_files[0]
            logging.info(f"Using markdown file: {main_markdown_file} for record {record.paper_id}")

            # Try to determine the original converter from metadata files
            original_converter_type = None
            converter_meta_files = glob.glob(os.path.join(artifact_dir, "*_converter.json"))
            if converter_meta_files:
                try:
                    with open(converter_meta_files[0], 'r') as cmf:
                        converter_meta = json.load(cmf)
                    original_converter_type = converter_meta.get("converter", "unknown").lower().replace("converter", "")
                    logging.info(f"Determined original converter type as '{original_converter_type}' from {converter_meta_files[0]}")
                except Exception as e:
                    logging.warning(f"Could not read converter type from {converter_meta_files[0]}: {e}. Falling back.")

            if not original_converter_type: # Fallback if not found in meta
                # Infer from markdown filename, e.g., markdown_mineru.md -> mineru
                md_filename_base = os.path.basename(main_markdown_file)
                if md_filename_base.startswith("markdown_") and md_filename_base.endswith(".md"):
                    original_converter_type = md_filename_base[len("markdown_"):-len(".md")]
                    logging.info(f"Inferred original converter type as '{original_converter_type}' from markdown filename.")
                elif md_filename_base == "jats_full_text.md":
                    original_converter_type = "jats"
                    logging.info(f"Inferred original converter type as 'jats' from JATS full text filename.")
                else:
                    original_converter_type = "unknown" # Default if cannot infer
                    logging.warning(f"Could not infer converter type for {main_markdown_file}, using 'unknown'.")

            # Find image files
            image_files = {}
            img_extensions = ['.jpg', '.jpeg', '.png', '.gif']
            for ext in img_extensions:
                for img_file in glob.glob(os.path.join(artifact_dir, f"*{ext}")):
                    img_id = os.path.basename(img_file).split('.')[0]
                    image_files[img_id] = os.path.basename(img_file)

            logging.info(f"Found {len(image_files)} images in {artifact_dir}")

            # Create OCR response from markdown
            class OCRPage:
                def __init__(self, page_num):
                    self.page_num = page_num
                    self.markdown = ""

            class OCRResponse:
                def __init__(self):
                    self.pages = []

            ocr_response = OCRResponse()

            with open(main_markdown_file, 'r', encoding='utf-8') as f:
                markdown_content = f.read()

            html_cleaner = HtmlTagConverter()
            cleaned_markdown_for_embedding = html_cleaner.clean_html(markdown_content, record.id)

            page = OCRPage(1)
            page.markdown = cleaned_markdown_for_embedding
            ocr_response.pages.append(page)

            embedding = None
            content_list = []

            if self.skip_chunk_embeddings:
                logging.info("Skipping chunk embedding generation because skip_chunk_embeddings=True")
            else:
                # Generate embeddings with special handling for JATS documents
                logging.info("Generating embeddings from downloaded artifact...")

                # For JATS documents, we need to extract and embed the abstract separately
                abstract_content = None
                if source_type == 'medpub' and original_converter_type == 'jats':
                    # Try to load the JATS converter metadata to get the abstract
                    jats_meta_path = os.path.join(artifact_dir, "jats_converter.json")
                    if os.path.exists(jats_meta_path):
                        try:
                            with open(jats_meta_path, 'r', encoding='utf-8') as f:
                                jats_meta = json.load(f)
                            abstract_content = jats_meta.get('extended_data', {}).get('abstract', '')
                            if abstract_content:
                                logging.info(f"Found abstract for JATS document: {len(abstract_content)} characters")
                            else:
                                logging.info("No abstract found in JATS metadata")
                        except Exception as e:
                            logging.warning(f"Could not load JATS metadata: {e}")

                embedding, embedding_path = self.embedder.embed(
                    ocr_response,
                    image_files,
                    artifact_dir,
                    arxiv_id=record.paper_id,
                    converter_type=original_converter_type, # Use determined original converter type
                    use_images=not self.text_only and bool(image_files),
                    batch_size=self.embedder_internal_batch_size, # Use renamed var
                    max_image_size=self.max_image_size,
                    max_images=self.max_images,
                    chunker_type=self.chunker_type,
                    sentence_chunker_on_gpu=self.sentence_chunker_on_gpu,
                    keep_artifacts=self.keep_artifacts
                )

                content_list = self.embedder.last_content_list or []

                # For JATS documents, add chunk categories to existing main text chunks
                if source_type == 'medpub' and original_converter_type == 'jats':
                    # Add chunk_category to existing text chunks (body text)
                    for chunk in content_list:
                        if chunk.get("type") == "text" and "chunk_category" not in chunk:
                            chunk["chunk_category"] = "body_text"
                    logging.info(f"Added 'body_text' category to {len([c for c in content_list if c.get('type') == 'text'])} existing text chunks")

                # For JATS documents, add abstract as a separate chunk if available
                if source_type == 'medpub' and abstract_content and abstract_content.strip():
                    logging.info("Adding abstract as separate chunk for JATS document")
                    # Create abstract embedding using embedder's interface
                    if self.embedder_type == "snowflake_siglip2":
                        # For Snowflake/SigLIP2, ensure model is loaded and use text_model directly
                        if self.embedder.text_model is None:
                            self.embedder._load()
                        device = "cuda" if torch.cuda.is_available() else "cpu"
                        abstract_embedding_np = self.embedder.text_model.encode([abstract_content], device=device)
                        abstract_embedding = torch.tensor(abstract_embedding_np[0])
                    elif self.embedder_type == "gemma3":
                        # For Gemma, use the model encode method
                        abstract_embedding = self.embedder.model.encode([abstract_content], convert_to_tensor=True)[0]
                    elif self.embedder_type == "jinav3":
                        # For Jina V3, ensure we get 1024-dimensional embeddings
                        abstract_embedding = self.embedder.model.encode([abstract_content],
                                                                        task=self.embedder.task,
                                                                        prompt_name=self.embedder.task,
                                                                        convert_to_tensor=True)[0]
                        logging.info(f"Generated Jina V3 abstract embedding with dimension: {abstract_embedding.shape[0]}")
                    else:
                        logging.error(f"Unknown embedder type: {self.embedder_type}")
                        abstract_embedding = None

                    # Add to embeddings list (only if embedding was successfully created)
                    if abstract_embedding is not None:
                        if isinstance(embedding, list):
                            embedding.append(abstract_embedding)
                        else:
                            embedding = [embedding, abstract_embedding]

                        # Add to content list with category marker
                        abstract_chunk = {
                            "type": "text",
                            "text": abstract_content,
                            "chunk_category": "abstract"
                        }
                        if isinstance(content_list, list):
                            content_list.append(abstract_chunk)
                        else:
                            content_list = [content_list, abstract_chunk]

                        logging.info(f"Added abstract chunk with {len(abstract_content)} characters")
                    else:
                        logging.warning("Failed to create abstract embedding, skipping abstract chunk")

                if embedding is None:
                    logging.error(f"Failed to generate embeddings for {record.paper_id}")
                    if source_type == 'medpub':
                        self.mark_medpub_record_failed(record, "Failed to generate embeddings")
                    else:
                        self._update_record_status(new_status='failed', record_id=record.id)
                    return

                # Save embeddings to database using appropriate method
                if source_type == 'medpub':
                    save_successful = self._save_medpub_chunk_embeddings(
                        record.hash, embedding, content_list, source_id, title, url
                    )
                else:
                    save_successful = self._save_chunk_embeddings(
                        record.hash, embedding, content_list, source_id, title, url
                    )

                if not save_successful:
                    logging.error(f"Error saving embeddings for {record.paper_id}")
                    if source_type == 'medpub':
                        self.mark_medpub_record_failed(record, "Failed to save embeddings")
                    else:
                        self._update_record_status(new_status='failed', record_id=record.id)
                    return

            # Extract and store introduction embeddings for arXiv documents
            if source_type != 'medpub':
                try:
                    intro_saved = self._extract_and_store_introduction_embedding(
                        record,
                        source_id,
                        cleaned_markdown_for_embedding
                    )
                    if intro_saved:
                        logging.info(f"Saved introduction embedding for {record.paper_id}")

                    if self.embed_abstracts:
                        self._extract_and_store_abstract_embedding(source_id)
                except Exception as intro_exc:
                    logging.exception(f"Error extracting introduction for {record.paper_id}: {intro_exc}")

            # Update record status
            if source_type == 'medpub':
                self.mark_medpub_record_completed(record)
            else:
                self._update_record_status(new_status='completed', record_id=record.id)

            # Clean up artifact directory unless keeping artifacts
            if not self.keep_artifacts:
                logging.info(f"Cleaning up artifact directory: {artifact_dir}")
                shutil.rmtree(artifact_dir)

            logging.info(f"=== Successfully processed converted record {record.paper_id} ===")

        except Exception as e:
            logging.exception(f"Error processing converted record {record.paper_id}: {str(e)}")
            self._update_record_status(new_status='failed', record_id=record.id)

    def _extract_and_store_introduction_embedding(self, record, source_id, cleaned_markdown_for_embedding: str) -> bool:
        """Extract introduction text from markdown, embed it, and save to section tables."""
        if not self.using_db or not cleaned_markdown_for_embedding:
            return False

        he = HeadingExtractor()
        metadata = he.extract_and_categorize_headings(cleaned_markdown_for_embedding)
        intro_sections = he.get_category_sections(metadata, 'introduction')
        if not intro_sections:
            logging.debug(f"No introduction section detected for {record.paper_id}")
            return False

        section_info = intro_sections[0]
        section_text = he.extract_section_content(
            cleaned_markdown_for_embedding,
            section_info['start_char'],
            section_info['end_char']
        )
        original_match = section_info['original_match']
        if section_text.startswith(original_match):
            section_text = section_text[len(original_match):]
        introduction_text = section_text.lstrip()
        if not introduction_text:
            logging.debug(f"Introduction text empty after trimming for {record.paper_id}")
            return False

        introduction_vector = None
        try:
            intro_tensor = self.embed_text_with_current_embedder(introduction_text)
            if isinstance(intro_tensor, torch.Tensor):
                introduction_vector = intro_tensor.detach().cpu().tolist()
            else:
                introduction_vector = [float(x) for x in intro_tensor]
        except Exception as embed_exc:
            logging.warning(f"Failed to embed introduction text for {record.paper_id}: {embed_exc}")
            introduction_vector = None

        resolved_id = source_id or record.id or record.hash or record.paper_id
        if not resolved_id:
            logging.warning(f"Unable to resolve source_id for {record.paper_id} when saving introduction")
            return False

        section_payload = {
            'source_id': str(resolved_id),
            'introduction_text': introduction_text
        }
        if introduction_vector is not None:
            section_payload['introduction_vector'] = introduction_vector

        self._save_section_data_batch([section_payload], use_staging=False)
        return True

    def _extract_and_store_abstract_embedding(self, source_id: int) -> bool:
        """Fetch abstract text for a record, embed it, and upsert into ts_arxiv_embed_abstract."""
        if not self.embed_abstracts:
            return False

        if not self.using_db or not self.embedder or not source_id:
            logging.info(
                "Abstract embedding skipped (using_db=%s, embedder=%s, source_id=%s)",
                self.using_db,
                bool(self.embedder),
                source_id,
            )
            return False

        try:
            source_id_int = int(source_id)
        except (TypeError, ValueError):
            logging.warning(f"Invalid source_id for abstract embedding: {source_id}")
            return False

        session = self.Session()
        try:
            abstract_text = session.query(TsArxiv.abstract).filter(TsArxiv.id == source_id_int).scalar()
        finally:
            session.close()

        if not abstract_text or not abstract_text.strip():
            logging.info(f"No abstract text for source_id {source_id_int}; skipping abstract embedding.")
            return False

        abstract_text = abstract_text.strip()
        try:
            logging.info(f"Embedding abstract for source_id {source_id_int}")
            abstract_tensor = self.embed_text_with_current_embedder(abstract_text)
        except Exception as embed_exc:
            logging.warning(f"Failed to embed abstract for source_id {source_id_int}: {embed_exc}")
            return False

        if isinstance(abstract_tensor, torch.Tensor):
            vector_list = abstract_tensor.detach().cpu().tolist()
        else:
            vector_list = [float(x) for x in abstract_tensor]

        payload = {
            'id': source_id_int,
            'vector': vector_list,
            'app_version': self.app_version
        }

        session = self.Session()
        try:
            stmt = pg_insert(TsArxivEmbedAbstract).values(payload)
            update_dict = {
                'vector': stmt.excluded.vector,
                'app_version': stmt.excluded.app_version
            }
            stmt = stmt.on_conflict_do_update(index_elements=['id'], set_=update_dict)
            session.execute(stmt)
            session.commit()
            logging.info(f"Saved abstract embedding for source_id {source_id}")
            return True
        except Exception as db_exc:
            session.rollback()
            logging.exception(f"Error saving abstract embedding for source_id {source_id}: {db_exc}")
            return False
        finally:
            session.close()

    def _table_has_column(self, table_obj, column_name: str) -> bool:
        """Return True if the underlying database table has the specified column."""
        if not getattr(self, 'engine', None):
            return False

        table_name = table_obj.__table__.name
        cache_key = table_name
        if cache_key not in self._table_columns_cache:
            try:
                inspector = inspect(self.engine)
                columns = {col['name'] for col in inspector.get_columns(table_name)}
            except Exception as exc:
                logging.warning(f"Could not inspect columns for table {table_name}: {exc}")
                columns = set()
            self._table_columns_cache[cache_key] = columns

        return column_name in self._table_columns_cache.get(cache_key, set())

    def _process_section_batch(self, batch: list, text_only: bool, use_staging: bool, save_to_db: bool, output_file_handle: Optional[object]):
        """Processes a batch of extracted section data for embedding and saving."""
        if not batch:
            return

        logging.info(f"Processing batch of {len(batch)} extracted sections...")

        final_results = batch
        if not text_only:
            intro_texts = [r['introduction_text'] for r in batch if r.get('introduction_text')]
            conclusion_texts = [r['conclusion_text'] for r in batch if r.get('conclusion_text')]

            # Debug: Log text stats
            if intro_texts:
                intro_lens = [len(t) for t in intro_texts]
                logging.info(f"Intro texts: {len(intro_texts)} | Min len: {min(intro_lens)} | Max len: {max(intro_lens)} | Avg len: {sum(intro_lens)/len(intro_lens):.1f}")
            if conclusion_texts:
                concl_lens = [len(t) for t in conclusion_texts]
                logging.info(f"Conclusion texts: {len(conclusion_texts)} | Min len: {min(concl_lens)} | Max len: {max(concl_lens)} | Avg len: {sum(concl_lens)/len(concl_lens):.1f}")

            logging.info(f"Embedding batch of {len(intro_texts)} intros and {len(conclusion_texts)} conclusions...")
            try:
                # Use text_model for Snowflake embedder
                encoder = self.embedder.text_model if hasattr(self.embedder, 'text_model') else self.embedder.model
                intro_vectors = iter(encoder.encode(intro_texts, batch_size=self.embedder_internal_batch_size, convert_to_tensor=True, show_progress_bar=True)) if intro_texts else iter([])
                conclusion_vectors = iter(encoder.encode(conclusion_texts, batch_size=self.embedder_internal_batch_size, convert_to_tensor=True, show_progress_bar=True)) if conclusion_texts else iter([])
            except Exception as e:
                logging.error(f"Error during batch embedding: {e}")
                raise

            final_results = []
            for res in batch:
                if res.get('introduction_text'):
                    try:
                        res['introduction_vector'] = next(intro_vectors).cpu().tolist()
                    except StopIteration:
                        logging.error("Mismatch in number of introduction texts and vectors.")
                if res.get('conclusion_text'):
                    try:
                        res['conclusion_vector'] = next(conclusion_vectors).cpu().tolist()
                    except StopIteration:
                        logging.error("Mismatch in number of conclusion texts and vectors.")
                final_results.append(res)

        if output_file_handle:
            for item in final_results:
                item_copy = item.copy()
                if not text_only:
                    # In embedding mode, remove text to keep file small
                    item_copy.pop('introduction_text', None)
                    item_copy.pop('conclusion_text', None)
                output_file_handle.write(json.dumps(item_copy) + '\n')

        if save_to_db:
            self._save_section_data_batch(final_results, use_staging)

    def _save_section_data_batch(self, results: list, use_staging: bool):
        """Saves a batch of section text and embeddings to the database."""
        if not self.using_db or not results:
            return

        # Determine tables based on flags
        TextTable = StagingArxivSections if use_staging else TsArxivSections
        if isinstance(self.embedder, JinaEmbeddingsV3Embedding):
            VectorTable = TsArxivEmbedSectionTextJinav3
            if use_staging:
                logging.warning("JinaV3 does not have a dedicated staging vector table, using production table.")
        else: # Default to snowflake/gemma
            VectorTable = StagingArxivEmbedSectionText if use_staging else TsArxivEmbedSectionText

        text_has_conclusion = self._table_has_column(TextTable, 'conclusion_text')
        vector_has_conclusion = self._table_has_column(VectorTable, 'conclusion_vector')

        # --- Resolve IDs ---
        source_ids_to_resolve = {r['source_id'] for r in results if not r['source_id'].isnumeric()}
        id_map = {}
        if source_ids_to_resolve:
            session = self.Session()
            try:
                records = session.query(TsArxiv.id, TsArxiv.hash).filter(TsArxiv.hash.in_(source_ids_to_resolve)).all()
                id_map = {rec.hash: rec.id for rec in records}
            finally:
                session.close()

        # --- Prepare data for DB ---
        text_to_upsert = []
        vector_to_upsert = []

        for res in results:
            source_id_str = res['source_id']
            source_id_int = int(source_id_str) if source_id_str.isnumeric() else id_map.get(source_id_str)
            if not source_id_int:
                logging.warning(f"Could not resolve source_id for '{source_id_str}', skipping DB save for this item.")
                continue

            intro_text = res.get('introduction_text')
            if intro_text:
                if '\x00' in intro_text:
                    logging.warning(f"Removed null bytes from intro text for source_id {source_id_str}")
                intro_text = remove_null_bytes(intro_text)

            text_payload = {'id': source_id_int, 'introduction_text': intro_text}

            if text_has_conclusion:
                concl_text = res.get('conclusion_text')
                if concl_text:
                    if '\x00' in concl_text:
                        logging.warning(f"Removed null bytes from conclusion text for source_id {source_id_str}")
                    concl_text = remove_null_bytes(concl_text)
                text_payload['conclusion_text'] = concl_text
            text_to_upsert.append(text_payload)

            # Vector payload
            if res.get('introduction_vector') or res.get('conclusion_vector'):
                vector_payload = {'id': source_id_int, 'introduction_vector': res.get('introduction_vector')}
                if vector_has_conclusion:
                    vector_payload['conclusion_vector'] = res.get('conclusion_vector')
                vector_to_upsert.append(vector_payload)

        # --- Upsert Text ---
        if text_to_upsert:
            session = self.Session()
            try:
                stmt = pg_insert(TextTable).values(text_to_upsert)
                update_dict = {}
                for c in stmt.excluded:
                    if c.name == 'id':
                        continue
                    if c.name == 'introduction_text' or (text_has_conclusion and c.name == 'conclusion_text'):
                        update_dict[c.name] = c
                stmt = stmt.on_conflict_do_update(index_elements=['id'], set_=update_dict)
                session.execute(stmt)
                session.commit()
                logging.info(f"Successfully upserted {len(text_to_upsert)} records into {TextTable.__tablename__}")
            except Exception as e:
                session.rollback()
                logging.exception(f"Error bulk saving section text to {TextTable.__tablename__}: {e}")
            finally:
                session.close()

        # --- Upsert Vectors ---
        if vector_to_upsert:
            session = self.Session()
            try:
                stmt = pg_insert(VectorTable).values(vector_to_upsert)
                update_dict = {}
                for c in stmt.excluded:
                    if c.name == 'id':
                        continue
                    if c.name == 'introduction_vector' or (vector_has_conclusion and c.name == 'conclusion_vector'):
                        update_dict[c.name] = c
                stmt = stmt.on_conflict_do_update(index_elements=['id'], set_=update_dict)
                session.execute(stmt)
                session.commit()
                logging.info(f"Successfully upserted {len(vector_to_upsert)} records into {VectorTable.__tablename__}")
            except Exception as e:
                session.rollback()
                logging.exception(f"Error bulk saving section vectors to {VectorTable.__tablename__}: {e}")
            finally:
                session.close()

    def process_section_tars(self, tar_dir: str, output_jsonl: Optional[str], save_to_db: bool, use_staging: bool, num_workers: int, only_introduction: bool = False, text_only: bool = False, resume_after_index: int = 0):
        """Processes a directory of tar files to extract, embed, and save introduction/conclusion sections using a producer-consumer pipeline."""
        import concurrent.futures

        logging.info(f"Starting section processing for tars in '{tar_dir}'")
        logging.info(f"Workers: {num_workers}, Save to DB: {save_to_db}, Use Staging: {use_staging}, Intro only: {only_introduction}, Text only: {text_only}")
        if not self.embedder and not text_only:
            logging.error("Embedder not initialized and not in text-only mode. Cannot proceed with embedding.")
            return

        tar_paths = glob.glob(os.path.join(tar_dir, "**/*.tar"), recursive=True)
        tar_paths = sorted(tar_paths)
        if resume_after_index > 0:
            if resume_after_index >= len(tar_paths):
                logging.warning(f"Resume index {resume_after_index} >= total TARs {len(tar_paths)}. Nothing to process.")
                return
            tar_paths = tar_paths[resume_after_index:]
            logging.info(f"Resuming from index {resume_after_index}: {len(tar_paths)} remaining TARs, starting with {tar_paths[0]}")

        if not tar_paths:
            logging.warning(f"No .tar files found in {tar_dir}")
            return
        logging.info(f"Found {len(tar_paths)} tar files to process.")

        # Use a Manager queue for safe inter-process communication.
        # Maxsize provides backpressure to prevent producers from filling memory if consumer is slow.
        manager = multiprocessing.Manager()
        q = manager.Queue(maxsize=num_workers * 4)
        SENTINEL = 'END_OF_EXTRACTION'

        # Helper function to signal when all producers are done
        def mark_queue_as_done(futures):
            concurrent.futures.wait(futures)
            q.put(SENTINEL)

        total_extracted_count = 0
        total_processed_count = 0  # Tracks successfully processed (embedded/saved) items
        output_file_handle = None
        if output_jsonl:
            output_file_handle = open(output_jsonl, 'a', encoding='utf-8')

        try:
            with ProcessPoolExecutor(max_workers=num_workers) as executor:
                # 1. Submit all text extraction tasks to the process pool (producers)
                tasks = [(path, "markdown", only_introduction, q) for path in tar_paths]
                # Map futures to TAR paths for debugging timeouts
                future_to_tar = {}
                for task, path in zip(tasks, tar_paths):
                    future = executor.submit(_section_extraction_worker, task)
                    future_to_tar[future] = path

                futures = list(future_to_tar.keys())

                logging.info(f"Submitted {len(tasks)} extraction tasks to {num_workers} workers. "
                            f"Consumer is now processing results...")

                # Start a thread to monitor futures and put the sentinel on the queue when done
                done_sentinel_thread = threading.Thread(target=mark_queue_as_done, args=(futures,))
                done_sentinel_thread.start()

                # 2. Main process becomes the consumer
                batch = []
                BATCH_SIZE_FOR_PROCESSING = 512 # A reasonable batch size for embedding or DB saving
                start_time = time.time()
                timeout_count = 0
                MAX_TIMEOUTS = 5

                while True:
                    try:
                        item = q.get(timeout=60)
                        timeout_count = 0  # Reset on success
                    except queue.Empty:
                        # Timeout: Log status
                        timeout_count += 1
                        alive_workers = sum(not f.done() for f in futures)
                        q_size = q.qsize()
                        hung_tars = [future_to_tar[f] for f in futures if not f.done()]
                        logging.warning(f"Queue get timeout ({timeout_count}/{MAX_TIMEOUTS}) | Alive futures: {alive_workers} | Queue size: {q_size} | Extracted: {total_extracted_count} | Hung TARs: {hung_tars[:5]} {'...' if len(hung_tars) > 5 else ''}")

                        if alive_workers == 0 and q_size == 0:
                            logging.info("All futures done and queue empty, but no SENTINEL? Forcing termination.")
                            break  # Exit loop

                        if timeout_count >= MAX_TIMEOUTS:
                            logging.error(f"Exceeded max timeouts ({MAX_TIMEOUTS}). Aborting consumer loop to prevent hang.")
                            # Optionally: Cancel remaining futures
                            for f in futures:
                                if not f.done():
                                    f.cancel()
                            break

                        continue

                    if item == SENTINEL:
                        logging.info("Received SENTINEL, breaking consumer loop.")
                        break

                    if isinstance(item, RuntimeError):
                        logging.error(f"Worker error: {item}")
                        continue

                    if not isinstance(item, dict):
                        logging.error(f"Skipping invalid queue item of type {type(item)}")
                        continue

                    # Now safe to append
                    total_extracted_count += 1
                    batch.append(item)

                    if len(batch) >= BATCH_SIZE_FOR_PROCESSING:
                        self._process_section_batch(batch, text_only, use_staging, save_to_db, output_file_handle)
                        total_processed_count += len(batch)
                        elapsed = time.time() - start_time
                        rate = total_extracted_count / elapsed if elapsed > 0 else 0
                        logging.info(f"Extracted/Processed {total_extracted_count}/{len(tar_paths)} files (queue size: {q.qsize()}) | Rate: {rate:.1f}/s")
                        batch = []

                # After loop: Process any remaining final batch
                if batch:
                    logging.info(f"Processing final partial batch of {len(batch)} items...")
                    self._process_section_batch(batch, text_only, use_staging, save_to_db, output_file_handle)
                    total_processed_count += len(batch)

                # Ensure all futures are done (optional, for logging)
                concurrent.futures.wait(futures)
                logging.info("All extraction futures completed.")

                logging.info(f"Successfully processed {total_processed_count} files with extracted sections.")

                # Wait for the sentinel thread to finish
                done_sentinel_thread.join()

                # Drain any remaining items in queue (safety)
                while q.qsize() > 0:
                    leftover = q.get()
                    logging.debug(f"Drained leftover queue item: {type(leftover)}")
        finally:
            if output_file_handle:
                output_file_handle.close()
                logging.info(f"Output saved to {output_jsonl}")

    def process_arxiv_abstracts(self, *, batch_size: int = 1_000) -> None:
        """
        One-batch-behind pipeline:
            encode batch N  → schedule INSERT(N)
            encode batch N+1→ wait INSERT(N) → schedule INSERT(N+1)
        No ids are duplicated and no work is wasted.
        """
        import logging, torch
        from concurrent.futures import ThreadPoolExecutor
        from sqlalchemy import exists, text

        log = logging.info
        AbstractTable   = self.embedder.get_abstract_table_class()
        expected_dim    = self.embedder.abstract_embedding_dim
        log("Embedding pipeline started … (%s → %s %dd)",
            self.embedder.NAME, AbstractTable.__tablename__, expected_dim)

        # helper for the background write
        def _insert(ids, vecs):
            upserts = [{"id": i, "vector": v} for i, v in zip(ids, vecs)]
            return _insert_abstract_upserts(self.Session, AbstractTable, upserts)

        executor = ThreadPoolExecutor(max_workers=1)
        pending  = None         # Future for the batch currently being written
        ids_prev = ()           # Stores IDs of the batch associated with the 'pending' future
        inflight = set()        # ids already fetched but not yet committed
        total_ok = total_skip = 0

        while True:
            # ── fetch next batch, excluding inflight & already done ────────────
            sess = self.Session()
            try:
                rows = (
                    sess.query(TsArxiv.id, TsArxiv.abstract)
                        .filter(
                            TsArxiv.abstract.isnot(None),
                            TsArxiv.abstract != "",
                            ~exists().where(AbstractTable.id == TsArxiv.id),
                            ~TsArxiv.id.in_(inflight)
                        )
                        .order_by(TsArxiv.id)
                        .limit(batch_size)
                        .with_for_update(skip_locked=True)
                        .all()
                )
                sess.commit()
            finally:
                sess.close()

            if not rows:
                break

            ids, texts = zip(*rows)
            inflight.update(ids)
            log("Fetched %d ids (in-flight=%d)", len(ids), len(inflight))

            # ── encode ---------------------------------------------------------
            vecs = [
                v.cpu().tolist()
                for v in self.embedder.model.encode(
                    [t.strip() for t in texts],
                    task=getattr(self.embedder, "task", None),
                    prompt_name=getattr(self.embedder, "task", None),
                    convert_to_tensor=True,
                    batch_size=self.embedder_internal_batch_size, # Use renamed var
                    show_progress_bar=True
                )
            ]

            # ── if an INSERT is still running, wait for it to finish -----------
            if pending is not None:
                written = pending.result()          # blocks only while INSERT finishes
                total_ok += written
                inflight.difference_update(ids_prev)  # ids_prev captured later
                log("Committed %d rows, queue free", written)
                pending = None

            # ── schedule this batch’s insert and loop --------------------------
            ids_prev = ids                           # remember for inflight removal
            pending  = executor.submit(_insert, ids, vecs)

        # flush last batch
        if pending:
            total_ok += pending.result()

        log("Done - inserted %d, skipped %d", total_ok, total_skip)


    def process_downloaded_record(self, record, file_path):
        """Process a downloaded file (PDF or NXML)."""
        logging.info(f"=== Starting process_downloaded_record for paper_id={record.paper_id} ===")

        # Detect file type
        file_ext = os.path.splitext(file_path)[1].lower()
        if file_ext == '.nxml':
            # Force converter type to jats for NXML files
            original_converter_type = self.converter_type
            self.converter_type = 'jats'
            logging.info(f"Detected NXML file, switching converter from {original_converter_type} to jats")

        try:
            config = {
                'arxiv_id': record.paper_id,
                'hash': record.hash,
                'source_id': record.id,
                'title': record.title,
                'url': record.url,
                'text_only': self.text_only,
                'skip_embedding': self.skip_embedding,
                'max_image_size': self.max_image_size,
                'batch_size': self.embedder_internal_batch_size, # Use renamed var
                'max_images': self.max_images,
                'output_dir': self.output_dir,
                'converter_type': self.converter_type,
                'chunker_type': self.chunker_type,
                'sentence_chunker_on_gpu': self.sentence_chunker_on_gpu,
                'persistent_converter': self.persistent_converter,
                'embedder': self.embedder,
                'keep_artifacts': self.keep_artifacts,
                's3_upload_artifacts': self.s3_upload_artifacts,
                # MinerU
                'mineru_backend': self.mineru_backend,
                'mineru_server_url': self.mineru_server_url,
                'mineru_parse_method': self.mineru_parse_method,
                'mineru_lang': self.mineru_lang,
                'mineru_first_pages'     : self.mineru_first_pages,
                'mineru_no_images_output': self.mineru_no_images_output,
                'mineru_table_enable'    : self.mineru_table_enable,
                'mineru_formula_enable'  : self.mineru_formula_enable,
            }
            logging.debug(f"Configuration: {config}")

            if not self.pdf_only:
                logging.info(f"Attempting to mark record {record.paper_id} as 'embedding'...")
                if not self._update_record_status(new_status='embedding', record_id=record.id):
                    logging.warning(f"Warning: Failed to mark record {record.paper_id} as 'embedding'. Proceeding anyway.")
                else:
                    logging.info(f"Successfully marked record {record.paper_id} as 'embedding'.")

            logging.info("Processing ArXiv document...")
            embedding, embedding_path, content_list, source_id, title, url = process_arxiv_document(
                record.paper_id, file_path, config,
                model=self.model, processor=self.processor
            )

            if embedding is None and not self.pdf_only:
                raise Exception("process_arxiv_document failed to generate embeddings")
            elif self.pdf_only:
                # Make sure S3 upload is mandatory in PDF-only mode
                if not self.s3_upload_artifacts or not self.s3_uploader:
                    raise ValueError("PDF-only mode requires s3_upload_artifacts to be configured")

                save_dir = os.path.join(self.output_dir, f"artifacts_{record.hash}")
                if os.path.exists(save_dir) and os.path.isdir(save_dir):
                    # Add metadata file for downstream embedding process
                    meta = {"source_id": record.id, "title": record.title, "url": record.url}
                    with open(os.path.join(save_dir, "meta.json"), "w") as f:
                        json.dump(meta, f, indent=2)

                    logging.info(f"Queueing directory {save_dir} for upload to S3")
                    task_id = self._queue_artifact_upload(
                        save_dir,
                        cached_file_path=file_path,
                        on_success=lambda _task: self._update_record_status(new_status='converted', record_id=record.id),
                        on_failure=lambda _task: self._update_record_status(new_status='failed', record_id=record.id),
                    )
                    if task_id:
                        logging.info(f"Queued upload task {task_id} for directory: {save_dir}")
                    else:
                        raise RuntimeError(f"Failed to queue S3 upload for {save_dir}")

                    logging.info("=== Finished process_downloaded_record successfully (PDF only) ===")
                    return None
                else:
                    logging.warning(f"No artifacts directory found for upload: {save_dir}")
                    raise Exception(f"Failed to create artifacts directory: {save_dir}")

            if embedding is not None and self.using_db:
                logging.info("Embeddings successfully generated, proceeding to database storage")
                save_successful = self._save_chunk_embeddings(
                        record.hash, embedding, content_list,
                        source_id, title, url
                )

                if not save_successful:
                    logging.error(f"Error saving embeddings for {record.paper_id}. Marking as failed.")
                    self._update_record_status(new_status='failed', record_id=record.id)
                    logging.info("=== Finished process_downloaded_record with embedding save errors ===")
                    return None

            # Only upload if s3_upload_artifacts is enabled and we have the uploader
            if self.s3_upload_artifacts and self.s3_uploader:
                save_dir = os.path.join(self.output_dir, f"artifacts_{record.hash}")
                if os.path.exists(save_dir) and os.path.isdir(save_dir):
                    logging.info(f"Queueing directory {save_dir} for upload to S3")

                    task_id = self._queue_artifact_upload(
                        save_dir,
                        cached_file_path=file_path if os.path.exists(file_path) else None
                    )
                    if task_id:
                        logging.info(f"Queued upload task {task_id} for directory: {save_dir}")
                    else:
                        logging.warning(f"S3 upload skipped for {record.paper_id}; no task queued.")
                else:
                    logging.warning(f"No artifacts directory found for upload: {save_dir}")
            else:
                # If no upload, delete directory if embedding is enabled and keep_artifacts is False
                if not self.pdf_only and not self.keep_artifacts:
                    save_dir = os.path.join(self.output_dir, f"artifacts_{record.hash}")
                    if os.path.exists(save_dir) and os.path.isdir(save_dir):
                        logging.info(f"Deleting artifacts directory: {save_dir}")
                        shutil.rmtree(save_dir)

            if embedding is not None and self.using_db:
                logging.info(f"Attempting to mark record {record.paper_id} as 'completed'...")
                self._update_record_status(new_status='completed', record_id=record.id)

            if self.pdf_only and os.path.isdir(os.path.join(self.output_dir, f"artifacts_{record.hash}")):
                meta = {"source_id": record.id, "title": record.title, "url": record.url}
                with open(os.path.join(self.output_dir, f"artifacts_{record.hash}", "meta.json"), "w") as f:
                    json.dump(meta, f, indent=2)

            logging.info("=== Finished process_downloaded_record successfully ===")
            return embedding
        except Exception as e:
            logging.exception(f"Error in process_downloaded_record for {record.paper_id}: {str(e)}")

            logging.error(f"Attempting to mark record {record.paper_id} as 'failed'...")
            self._update_record_status(new_status='failed', record_id=record.id)

            logging.info("=== Finished process_downloaded_record with errors ===")
            return None
        finally:
            # Restore original converter type if it was changed
            if file_ext == '.nxml' and 'original_converter_type' in locals():
                self.converter_type = original_converter_type

    def process_url(self, arxiv_url, hash_id=None):
        try:
            if arxiv_url.startswith("http"):
                arxiv_id = extract_arxiv_id(arxiv_url)
            else:
                arxiv_id = arxiv_url

            logging.info(f"Using arXiv ID: {arxiv_id}")

            hash_id = hash_id or arxiv_id.replace(".", "_")

            # Query TsArxiv for metadata
            source_id, title, url = None, None, None
            if self.using_db:
                session = self.Session()
                try:
                    arxiv_record = session.query(TsArxiv).filter(TsArxiv.paper_id == arxiv_id).first()
                    if arxiv_record:
                        source_id = arxiv_record.id
                        title = arxiv_record.title
                        url = arxiv_record.url
                    else:
                        logging.warning(f"Warning: No TsArxiv record found for paper_id {arxiv_id}. Using default values.")
                        title = arxiv_id
                        url = f"https://arxiv.org/abs/{arxiv_id}"
                finally:
                    session.close()

            class MockRecord:
                def __init__(self, paper_id, hash_val, source_id, title, url):
                    self.paper_id = paper_id
                    self.hash = hash_val
                    self.id = source_id
                    self.title = title
                    self.url = url

            mock_record = MockRecord(arxiv_id, hash_id, source_id, title, url)

            pdf_manager = PDFManager(
                s3_client=self.s3_client,
                bucket=self.bucket,
                cache_dir=self.cache_dir,
                url_throttle_seconds=self.url_throttle_seconds,
                max_download_threads=1
            )
            pdf_manager.start_downloading([mock_record], lambda rec, pdf: self.process_downloaded_record(rec, pdf))

            return None
        except Exception as e:
            logging.error(f"Error processing URL {arxiv_url}: {e}")
            return None

    def embed_text_with_current_embedder(self, text: str) -> torch.Tensor:
        """
        Embed a single text using the current embedder, handling different embedder types.

        Args:
            text: The text to embed

        Returns:
            A PyTorch tensor containing the embedding
        """
        if not self.embedder:
            raise ValueError("No embedder initialized")

        text = text.strip()
        if not text:
            raise ValueError("Empty text provided for embedding")

        if self.embedder_type == "snowflake_siglip2":
            # For Snowflake/SigLIP2, ensure model is loaded and use text_model directly
            if self.embedder.text_model is None:
                self.embedder._load()
            device = "cuda" if torch.cuda.is_available() else "cpu"
            embedding_np = self.embedder.text_model.encode([text], device=device)
            return torch.tensor(embedding_np[0])
        elif self.embedder_type == "gemma3":
            # For Gemma, use the model encode method
            return self.embedder.model.encode([text], convert_to_tensor=True)[0]
        elif self.embedder_type == "jinav3":
            # For Jina V3, ensure we get the correct dimensional embeddings
            return self.embedder.model.encode([text],
                                            task=self.embedder.task,
                                            prompt_name=self.embedder.task,
                                            convert_to_tensor=True)[0]
        else:
            raise ValueError(f"Unknown embedder type: {self.embedder_type}")

    def process_pickle_embeddings(self, pickle_file: str, output_file: str, start_index: int = 0, count: int = None, batch_save_size: int = 5000):
        """
        Process a pickle file to embed introduction_text and conclusion_text fields.
        Automatically saves partial results every batch_save_size records to prevent data loss.

        Args:
            pickle_file: Path to input pickle file
            output_file: Path to output pickle file (base name for partial files)
            start_index: Starting index for processing (default: 0)
            count: Number of records to process (default: all remaining)
            batch_save_size: Number of records to process before saving a partial file (default: 5000)
        """
        import os
        import time

        if not self.embedder:
            raise ValueError("No embedder initialized. Cannot proceed with pickle embedding mode.")

        logging.info(f"Loading pickle file: {pickle_file}")

        # Load the pickle file
        try:
            with open(pickle_file, 'rb') as f:
                data = pickle.load(f)
        except Exception as e:
            logging.error(f"Error loading pickle file {pickle_file}: {e}")
            raise

        if not isinstance(data, list):
            logging.error(f"Expected pickle file to contain a list, got {type(data)}")
            raise ValueError("Pickle file must contain a list of records")

        total_records = len(data)
        logging.info(f"Loaded {total_records} records from pickle file")

        # Validate start_index
        if start_index < 0 or start_index >= total_records:
            logging.error(f"Invalid start_index {start_index}. Must be between 0 and {total_records-1}")
            raise ValueError(f"start_index out of range")

        # Determine end index
        if count is None:
            end_index = total_records
            count = total_records - start_index
        else:
            end_index = min(start_index + count, total_records)
            count = end_index - start_index

        logging.info(f"Processing records {start_index} to {end_index-1} ({count} records)")
        logging.info(f"Will save partial results every {batch_save_size} records")

        # Validate that records have the expected fields (more flexible validation)
        sample_record = data[start_index] if data else {}

        # Always require 'id'
        if 'id' not in sample_record:
            logging.error(f"Sample record missing required 'id' field")
            logging.error(f"Available fields in sample record: {list(sample_record.keys())}")
            raise ValueError("Records must contain 'id' field")

        # Check for at least one text field
        text_fields = ['introduction_text', 'conclusion_text']
        available_text_fields = [field for field in text_fields if field in sample_record]

        if not available_text_fields:
            logging.error(f"Sample record missing all text fields. Need at least one of: {text_fields}")
            logging.error(f"Available fields in sample record: {list(sample_record.keys())}")
            raise ValueError(f"Records must contain at least one of: {text_fields}")

        logging.info(f"Available text fields: {available_text_fields}")

        logging.info(f"Using {self.embedder_type} embedder for text embedding")
        if hasattr(self.embedder, 'text_embedding_dim'):
            logging.info(f"Expected embedding dimension: {self.embedder.text_embedding_dim}")

        # Prepare output filename components
        output_base = os.path.splitext(output_file)[0]
        output_ext = os.path.splitext(output_file)[1] or '.pkl'

        # Process records with batched saving
        results = []
        processed_count = 0
        error_count = 0
        batch_number = 0
        saved_files = []
        start_time = time.time()

        for i in range(start_index, end_index):
            try:
                record = data[i]
                record_id = record['id']
                introduction_text = record.get('introduction_text', '')
                conclusion_text = record.get('conclusion_text', '')

                # Log progress every 100 records with detailed stats
                if processed_count % 100 == 0 and processed_count > 0:
                    elapsed_time = time.time() - start_time
                    records_per_second = processed_count / elapsed_time if elapsed_time > 0 else 0
                    remaining_records = count - processed_count
                    eta_seconds = remaining_records / records_per_second if records_per_second > 0 else 0
                    eta_minutes = eta_seconds / 60
                    progress_percent = (processed_count / count) * 100

                    logging.info(f"Progress: {processed_count}/{count} ({progress_percent:.1f}%) | "
                            f"Errors: {error_count} | "
                            f"Speed: {records_per_second:.1f} rec/sec | "
                            f"ETA: {eta_minutes:.1f} min | "
                            f"Batch: {len(results)}/{batch_save_size}")
                elif processed_count == 0:
                    logging.info(f"Starting processing: {count} records total")

                # Embed introduction text (if available)
                introduction_vector = None
                if introduction_text and introduction_text.strip():
                    try:
                        introduction_vector = self.embed_text_with_current_embedder(introduction_text)
                        introduction_vector = introduction_vector.cpu().tolist()  # Convert to list for pickle
                        logging.debug(f"Generated introduction embedding with dimension: {len(introduction_vector)}")
                    except Exception as e:
                        logging.warning(f"Failed to embed introduction text for record {record_id}: {e}")
                        introduction_vector = None
                elif 'introduction_text' in record:
                    logging.debug(f"Empty introduction_text for record {record_id}")

                # Embed conclusion text (if available)
                conclusion_vector = None
                if conclusion_text and conclusion_text.strip():
                    try:
                        conclusion_vector = self.embed_text_with_current_embedder(conclusion_text)
                        conclusion_vector = conclusion_vector.cpu().tolist()  # Convert to list for pickle
                        logging.debug(f"Generated conclusion embedding with dimension: {len(conclusion_vector)}")
                    except Exception as e:
                        logging.warning(f"Failed to embed conclusion text for record {record_id}: {e}")
                        conclusion_vector = None
                elif 'conclusion_text' in record:
                    logging.debug(f"Empty conclusion_text for record {record_id}")

                # Skip record if no embeddings were generated
                if introduction_vector is None and conclusion_vector is None:
                    logging.warning(f"No embeddings generated for record {record_id} - skipping")
                    error_count += 1
                    processed_count += 1
                    continue

                # Create result record
                result_record = {
                    'id': record_id,
                    'introduction_vector': introduction_vector,
                    'conclusion_vector': conclusion_vector
                }

                results.append(result_record)
                processed_count += 1

                # Save partial results when batch is full
                if len(results) >= batch_save_size:
                    batch_start_idx = start_index + (batch_number * batch_save_size)
                    batch_end_idx = batch_start_idx + len(results) - 1

                    partial_filename = f"{output_base}_partial_{batch_start_idx:06d}-{batch_end_idx:06d}{output_ext}"

                    elapsed_time = time.time() - start_time
                    progress_percent = (processed_count / count) * 100
                    logging.info(f"💾 Saving batch {batch_number + 1}: {len(results)} records to {partial_filename}")
                    logging.info(f"📊 Overall progress: {processed_count}/{count} ({progress_percent:.1f}%) completed in {elapsed_time/60:.1f} minutes")

                    try:
                        with open(partial_filename, 'wb') as f:
                            pickle.dump(results, f)
                        saved_files.append(partial_filename)
                        logging.info(f"✅ Successfully saved batch {batch_number + 1}")
                    except Exception as e:
                        logging.error(f"❌ Error saving batch {batch_number + 1} to {partial_filename}: {e}")
                        raise

                    # Clear results for next batch
                    results = []
                    batch_number += 1

            except Exception as e:
                logging.error(f"Error processing record {i}: {e}")
                error_count += 1
                processed_count += 1
                continue

        # Save final batch if there are remaining results
        if results:
            batch_start_idx = start_index + (batch_number * batch_save_size)
            batch_end_idx = batch_start_idx + len(results) - 1

            # If this is the only batch (total count <= batch_save_size), use the original filename
            if batch_number == 0 and count <= batch_save_size:
                final_filename = output_file
                logging.info(f"💾 Saving single output file: {len(results)} records to {final_filename}")
            else:
                final_filename = f"{output_base}_partial_{batch_start_idx:06d}-{batch_end_idx:06d}{output_ext}"
                logging.info(f"💾 Saving final batch: {len(results)} records to {final_filename}")

            try:
                with open(final_filename, 'wb') as f:
                    pickle.dump(results, f)
                saved_files.append(final_filename)
                logging.info(f"✅ Successfully saved final batch to {final_filename}")
            except Exception as e:
                logging.error(f"❌ Error saving final batch to {final_filename}: {e}")
                raise

        total_time = time.time() - start_time
        avg_speed = processed_count / total_time if total_time > 0 else 0

        # Final progress update
        logging.info(f"🎉 COMPLETED: {processed_count}/{count} (100.0%) | "
                f"Errors: {error_count} | "
                f"Total time: {total_time/60:.1f} min | "
                f"Avg speed: {avg_speed:.1f} rec/sec")

        # Print summary
        logging.info("=== Pickle Embedding Summary ===")
        logging.info(f"Input file: {pickle_file}")
        logging.info(f"Records processed: {processed_count}")
        logging.info(f"Records with errors: {error_count}")
        logging.info(f"Total processing time: {total_time/60:.1f} minutes")
        logging.info(f"Average processing speed: {avg_speed:.1f} records/second")
        logging.info(f"Embedder used: {self.embedder_type}")
        logging.info(f"Batch save size: {batch_save_size}")
        logging.info(f"Total batches saved: {len(saved_files)}")
        logging.info("Saved files:")
        for i, filename in enumerate(saved_files, 1):
            file_size_mb = os.path.getsize(filename) / (1024 * 1024) if os.path.exists(filename) else 0
            logging.info(f"  {i}. {filename} ({file_size_mb:.1f} MB)")

        # If multiple files were created, provide merge instructions
        if len(saved_files) > 1:
            logging.info("\n=== Merge Instructions ===")
            logging.info("To merge all partial files into a single file, use:")
            logging.info("```python")
            logging.info("import pickle")
            logging.info("all_results = []")
            logging.info("partial_files = [")
            for filename in saved_files:
                logging.info(f"    '{filename}',")
            logging.info("]")
            logging.info("for filename in partial_files:")
            logging.info("    with open(filename, 'rb') as f:")
            logging.info("        batch_data = pickle.load(f)")
            logging.info("        all_results.extend(batch_data)")
            logging.info(f"with open('{output_file}', 'wb') as f:")
            logging.info("    pickle.dump(all_results, f)")
            logging.info("```")

    def _download_from_s3(self, record: Any) -> Optional[str]:
        """Download PDF from S3, with URL fallback if S3 fails. Tries both .pdf and .jpg extensions."""
        if not self.download_client or not self.download_bucket:
            raise ValueError("S3 download client and bucket must be configured for S3 downloads")

        # Check cache first (like DocumentManager)
        cache_path = os.path.join(self.cache_dir, f"{record.hash}.pdf")
        if os.path.exists(cache_path) and self._validate_pdf(cache_path):
            logging.info(f"Cache hit for {record.paper_id}: {cache_path}")
            return cache_path

        # Try S3 download with both .pdf and .jpg extensions
        extensions_to_try = ['.pdf', '.jpg']

        for ext in extensions_to_try:
            s3_key = f"{self.s3_download_prefix}{record.hash}{ext}"

            try:
                logging.info(f"Downloading from S3: {s3_key}")

                self.download_client.download_file(self.download_bucket, s3_key, cache_path)

                # Validate the PDF (regardless of source extension, file should be PDF content)
                if os.path.exists(cache_path) and self._validate_pdf(cache_path):
                    logging.info(f"Successfully downloaded PDF from S3 with {ext} extension: {s3_key}")
                    return cache_path
                else:
                    logging.warning(f"S3 download completed but file validation failed for {s3_key}: {cache_path}")
                    if os.path.exists(cache_path):
                        os.remove(cache_path)
            except Exception as e:
                logging.warning(f"S3 download failed for {s3_key}: {e}")
                if os.path.exists(cache_path):
                    os.remove(cache_path)

        logging.warning(f"Failed to download PDF from S3 with any extension (.pdf, .jpg) for {record.paper_id}")

        # S3 failed: optionally fall back to URL download
        if self.s3_no_url_fallback:
            logging.warning(f"S3 download failed/invalid for {record.paper_id}; skipping URL fallback due to --s3_no_url_fallback")
            return None
        logging.info(f"S3 failed, falling back to URL download for {record.paper_id}")
        return self._download_from_url_with_retries(record)

    def _download_from_url_with_retries(self, record):
        """
        Serialised downloader:
        • at most N concurrent requests (semaphore)
        • optional min-gap between *starts* of requests (url_throttle_seconds)
        """
        # Safety guard: if running in S3 mode and fallback is disabled, do not attempt URL.
        if self.source == 's3' and getattr(self, 's3_no_url_fallback', False):
            logging.warning("URL download disabled by --s3_no_url_fallback for %s; skipping.", record.paper_id)
            return None
        import requests, time, os, logging
        from requests.adapters import HTTPAdapter
        try:
            from urllib3.util.retry import Retry
        except Exception:
            Retry = None

        cache_path = os.path.join(self.cache_dir, f"{record.hash}.pdf")
        pdf_url    = f"https://arxiv.org/pdf/{record.paper_id}.pdf"

        if os.path.exists(cache_path) and self._validate_pdf(cache_path):
            logging.info("Cache hit for %s", record.paper_id)
            return cache_path

        # Create a pooled HTTP session once
        if self._http_session is None:
            sess = requests.Session()
            # Use retries that respect Retry-After when available
            if Retry is not None:
                retry = Retry(
                    total=3,
                    backoff_factor=0.5,
                    status_forcelist=[429, 500, 502, 503, 504],
                    respect_retry_after_header=True,
                )
                adapter = HTTPAdapter(pool_connections=64, pool_maxsize=64, max_retries=retry)
            else:
                adapter = HTTPAdapter(pool_connections=64, pool_maxsize=64, max_retries=0)
            sess.mount('https://', adapter)
            sess.headers.update({'User-Agent': 'arxivapp-thumbnailer/1.0', 'Accept': 'application/pdf'})
            self._http_session = sess
        else:
            sess = self._http_session

        for attempt in range(1, 4):
            try:
                with self._url_download_sem:                       # ⇦ one thread only
                    # ── optional spacing ─────────────────────────
                    gap = time.time() - self._url_last_start
                    wait = max(0.0, self.url_throttle_seconds - gap)
                    if wait:
                        logging.debug("Throttle %.2fs before %s", wait, record.paper_id)
                        time.sleep(wait)
                    self._url_last_start = time.time()             # reserve the slot
                    # ── do the request ───────────────────────────
                    logging.info("GET %s (attempt %d/3)", pdf_url, attempt)
                    r = sess.get(pdf_url, stream=True, timeout=60)
                    r.raise_for_status()
                    # Guard against HTML or other content served with 200
                    ctype = (r.headers.get('Content-Type') or '').lower()
                    if 'application/pdf' not in ctype:
                        raise ValueError(f"unexpected content-type: {ctype}")

                    tmp = cache_path + ".part"
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(65536):
                            f.write(chunk)
                    os.replace(tmp, cache_path)

                if self._validate_pdf(cache_path):
                    logging.info("✓ downloaded %s", record.paper_id)
                    return cache_path
                raise ValueError("invalid PDF header")

            except Exception as e:
                logging.warning("Download attempt %d/3 failed for %s: %s",
                                attempt, record.paper_id, e)
                for p in (cache_path, cache_path + ".part"):
                    try:
                        if os.path.exists(p):
                            os.remove(p)
                    except OSError:
                        pass
                if attempt < 3:
                    time.sleep(2 ** attempt)                        # 2 s, 4 s back-off

        logging.error("All attempts failed for %s", record.paper_id)
        return None

    def _validate_pdf(self, path: str) -> bool:
        """Validate a PDF by checking its magic number."""
        try:
            with open(path, 'rb') as f:
                return f.read(4) == b'%PDF'
        except:
            return False

    def shutdown(self):
        """
        Properly shut down the ArxivManager, including any background tasks.
        """
        # Stop the heartbeat thread if it's running
        if hasattr(self, 'heartbeat_running') and self.heartbeat_running:
            logging.info("Stopping heartbeat thread...")
            self.heartbeat_running = False
            if hasattr(self, 'heartbeat_thread') and self.heartbeat_thread and self.heartbeat_thread.is_alive():
                self.heartbeat_thread.join(timeout=2)
            logging.info("Heartbeat thread stopped.")

        if hasattr(self, 'download_executor'):
            logging.info("Shutting down download executor...")
            # Check if it was even started, e.g. if an error happened in __init__
            if self.download_executor:
                 # No new tasks, wait for existing to complete (though they should be done if producer finished)
                self.download_executor.shutdown(wait=True, cancel_futures=False)
            logging.info("Download executor shut down.")

        # Ensure consumer queue is empty or sentinel is processed if consumer ran in a thread not joined elsewhere
        # For the current design, start_processing_with_batching joins its consumer thread.
        # If other modes were to use the queue, they'd need their own join/sentinel logic.

        if self.s3_uploader:
            logging.info("Waiting for S3 uploads to complete...")
            self.s3_uploader.wait_for_completion()
            self.s3_uploader.shutdown(wait=True)
            logging.info("S3 uploader has been shut down.")

def generate_pdf_thumbnails(pdf_path, output_dir, thumbnail_width=150, max_pages=8):
    """
    Generate thumbnail screenshots of PDF pages as JPG files.

    Args:
        pdf_path: Path to the PDF file
        output_dir: Directory to save thumbnails
        thumbnail_width: Width of thumbnails in pixels (preserves aspect ratio)
        max_pages: Maximum number of pages to process

    Returns:
        List of thumbnail file paths
    """
    if not PDF2IMAGE_AVAILABLE:
        raise ImportError("pdf2image library is required for thumbnail generation. Install with: pip install pdf2image")

    os.makedirs(output_dir, exist_ok=True)
    thumbnail_paths = []

    logging.info(f"Generating thumbnails from {pdf_path} (width={thumbnail_width}px, max_pages={max_pages})")
    import time as _time
    _t0_total = _time.perf_counter()

    # Convert PDF pages to images
    _t0_convert = _time.perf_counter()
    pages = convert_from_path(pdf_path, dpi=150, first_page=1, last_page=max_pages)
    _t1_convert = _time.perf_counter()
    tprof(f"pdf2image.convert_from_path: pages={len(pages)} time={( _t1_convert - _t0_convert):.3f}s")

    sum_resize = 0.0
    sum_rgb = 0.0
    sum_save = 0.0
    total_bytes = 0

    for i, page in enumerate(pages, 1):
        # Calculate height to preserve aspect ratio
        original_width, original_height = page.size
        aspect_ratio = original_height / original_width
        thumbnail_height = int(thumbnail_width * aspect_ratio)

        # Resize the image
        _t0_resize = _time.perf_counter()
        thumbnail = page.resize((thumbnail_width, thumbnail_height), Image.Resampling.LANCZOS)
        _t1_resize = _time.perf_counter()
        sum_resize += (_t1_resize - _t0_resize)

        # Save thumbnail as JPG
        thumbnail_filename = f"thumbnail_page_{i:02d}.jpg"
        thumbnail_path = os.path.join(output_dir, thumbnail_filename)

        # Convert RGBA to RGB if necessary for JPEG format
        _t0_rgb = _time.perf_counter()
        if thumbnail.mode in ('RGBA', 'LA', 'P'):
            rgb_thumbnail = Image.new('RGB', thumbnail.size, (255, 255, 255))
            rgb_thumbnail.paste(thumbnail, mask=thumbnail.split()[-1] if thumbnail.mode == 'RGBA' else None)
            thumbnail = rgb_thumbnail
        _t1_rgb = _time.perf_counter()
        sum_rgb += (_t1_rgb - _t0_rgb)

        _t0_save = _time.perf_counter()
        thumbnail.save(thumbnail_path, "JPEG", optimize=True, quality=85)
        _t1_save = _time.perf_counter()
        sum_save += (_t1_save - _t0_save)
        try:
            total_bytes += os.path.getsize(thumbnail_path)
        except Exception:
            pass
        thumbnail_paths.append(thumbnail_path)

        logging.info(f"Generated thumbnail {i}/{len(pages)}: {thumbnail_path} ({thumbnail_width}x{thumbnail_height}px)")
    _t1_total = _time.perf_counter()
    t_total = _t1_total - _t0_total
    mb = total_bytes / (1024 * 1024) if total_bytes else 0.0
    pages_n = len(pages)
    if pages_n:
        tprof(
            f"summary: pages={pages_n} total={t_total:.3f}s convert={( _t1_convert - _t0_convert):.3f}s "
            f"resize_sum={sum_resize:.3f}s rgb_sum={sum_rgb:.3f}s save_sum={sum_save:.3f}s "
            f"avg_per_page={t_total/pages_n:.3f}s out={mb:.2f}MB ({(mb/t_total) if t_total>0 else 0:.2f} MB/s)"
        )
    return thumbnail_paths

def upload_thumbnails_to_s3(thumbnail_paths, s3_uploader, s3_prefix, hash_id, cleanup_files: bool = False):
    """
    Upload individual thumbnail files to S3.

    Args:
        thumbnail_paths: List of local thumbnail file paths
        s3_uploader: BackgroundS3Uploader instance
        s3_prefix: S3 key prefix for uploads
        hash_id: Hash ID for organizing files

    Returns:
        List of S3 upload task IDs
    """
    upload_tasks = []

    # Create 2-digit hex directory (00-ff) from hash_id for subdirectory organization
    hex_subdir = hash_id[:2].lower() if len(hash_id) >= 2 else "00"

    # Ensure s3_prefix ends with /
    if s3_prefix and not s3_prefix.endswith('/'):
        s3_prefix += '/'

    for thumbnail_path in thumbnail_paths:
        if not os.path.exists(thumbnail_path):
            logging.warning(f"Thumbnail file not found: {thumbnail_path}")
            continue

        filename = os.path.basename(thumbnail_path)
        s3_key = f"{s3_prefix}{hex_subdir}/{hash_id}/{filename}"

        qsize_before = None
        try:
            qsize_before = s3_uploader.get_queue_size()
        except Exception:
            pass
        _t0_q = time.perf_counter()
        # Per-file cleanup callback to remove the local JPG after a successful upload
        def _cleanup(task, success):
            if not cleanup_files:
                return
            try:
                fp = task.get('file_path')
                if fp and os.path.isfile(fp):
                    os.remove(fp)
            except Exception as e:
                logging.debug(f"Cleanup skipped for {task.get('file_path')}: {e}")
            # Try to prune empty dirs: .../thumbnails and the artifact dir
            try:
                if fp:
                    thumb_dir = os.path.dirname(fp)
                    if os.path.isdir(thumb_dir) and not os.listdir(thumb_dir):
                        os.rmdir(thumb_dir)
                        art_dir = os.path.dirname(thumb_dir)
                        if os.path.isdir(art_dir) and not os.listdir(art_dir):
                            os.rmdir(art_dir)
            except Exception:
                pass

        task_id = s3_uploader.queue_upload(
            key=s3_key,
            file_path=thumbnail_path,
            extra_args={'ContentType': 'image/jpeg'},
            cleanup_callback=_cleanup if cleanup_files else None
        )
        _t1_q = time.perf_counter()
        if qsize_before is not None:
            tprof(
                f"queue_upload: +1 to S3 queue (was {qsize_before}) in {(_t1_q - _t0_q):.3f}s -> key={s3_key}"
            )
        upload_tasks.append(task_id)
        logging.info(f"Queued thumbnail upload task {task_id}: {filename} -> {s3_key}")

    return upload_tasks

def handle_thumbnails_only_mode(args: argparse.Namespace, manager: ArxivManager):
    """Handles the logic for --thumbnails_only mode (generating PDF thumbnails only)."""
    logging.info("Starting thumbnails-only mode.")
    # Start periodic uploader status reporter if profiling
    reporter_stop = threading.Event()
    def _report_uploader_status():
        while not reporter_stop.wait(THUMB_PROFILE_INTERVAL):
            try:
                if manager and getattr(manager, 's3_uploader', None):
                    status = manager.s3_uploader.get_status()
                    tprof(
                        f"uploader status: queued={status.get('queued')} in_progress={status.get('in_progress')} "
                        f"completed={status.get('completed')} failed={status.get('failed')} timeouts={status.get('timeouts')} "
                        f"workers={status.get('workers')} healthy={status.get('s3_healthy')}"
                    )
            except Exception as e:
                tprof(f"uploader status error: {e}")

    if not PDF2IMAGE_AVAILABLE:
        logging.error("pdf2image library is required for thumbnail generation. Install with: pip install pdf2image")
        return

    if args.arxiv_url:
        # Single URL mode
        try:
            arxiv_id = extract_arxiv_id(args.arxiv_url)
            hash_id = args.hash_id or arxiv_id

            save_dir = setup_output_dirs(hash_id, args.output_dir)

            # Download PDF
            from utils import download_pdf
            pdf_path = download_pdf(arxiv_id, save_dir)

            # Generate thumbnails
            thumbnail_dir = os.path.join(save_dir, "thumbnails")
            tprof("starting thumbnail generation (single URL)")
            thumbnail_paths = generate_pdf_thumbnails(
                pdf_path,
                thumbnail_dir,
                args.thumbnail_width,
                args.thumbnail_pages
            )

            # Upload individual thumbnails to S3 if configured
            if args.s3_upload_artifacts and manager.s3_uploader:
                tprof("queuing S3 uploads (single URL)")
                upload_tasks = upload_thumbnails_to_s3(
                    thumbnail_paths,
                    manager.s3_uploader,
                    manager.s3_upload_artifacts,
                    hash_id,
                    cleanup_files=not args.keep_artifacts
                )
                logging.info(f"Queued {len(upload_tasks)} thumbnail upload tasks")

            logging.info(f"Generated {len(thumbnail_paths)} thumbnails in {thumbnail_dir}")

        except Exception as e:
            logging.error(f"Error processing {args.arxiv_url}: {e}")

    elif args.local_file:
        # Local file(s) mode
        files = []
        for file_arg in args.local_file:
            if ',' in file_arg:
                files.extend(f.strip() for f in file_arg.split(','))
            else:
                files.append(file_arg)

        for pdf_path in files:
            if not pdf_path.lower().endswith('.pdf'):
                logging.warning(f"Skipping non-PDF file: {pdf_path}")
                continue

            if not os.path.exists(pdf_path):
                logging.error(f"File not found: {pdf_path}")
                continue

            try:
                # Create output directory based on filename
                filename = os.path.splitext(os.path.basename(pdf_path))[0]
                save_dir = setup_output_dirs(filename, args.output_dir)

                # Generate thumbnails
                thumbnail_dir = os.path.join(save_dir, "thumbnails")
                tprof(f"starting thumbnail generation (local file {filename})")
                thumbnail_paths = generate_pdf_thumbnails(
                    pdf_path,
                    thumbnail_dir,
                    args.thumbnail_width,
                    args.thumbnail_pages
                )

                # Upload individual thumbnails to S3 if configured
                if args.s3_upload_artifacts and manager.s3_uploader:
                    tprof(f"queuing S3 uploads (local file {filename})")
                    upload_tasks = upload_thumbnails_to_s3(
                        thumbnail_paths,
                        manager.s3_uploader,
                        manager.s3_upload_artifacts,
                        filename,
                        cleanup_files=not args.keep_artifacts
                    )
                    logging.info(f"Queued {len(upload_tasks)} thumbnail upload tasks")

                logging.info(f"Generated {len(thumbnail_paths)} thumbnails for {pdf_path} in {thumbnail_dir}")

            except Exception as e:
                logging.error(f"Error processing {pdf_path}: {e}")

    else:
        # Database mode - process PDFs from database
        logging.info("Processing PDFs from database for thumbnail generation")
        if THUMB_PROFILE:
            threading.Thread(target=_report_uploader_status, daemon=True).start()

        records = manager.get_records_from_database(
            total_limit=args.max_session_records,
            min_id=args.min_id,
            max_id=args.max_id
        )
        if not records:
            logging.warning("No records found in database")
            return

        logging.info(f"Found {len(records)} records for thumbnail generation")

        # Optimized thumbnail processing - bypass PDFManager overhead for fast workloads
        logging.info(f"Processing batch of {len(records)} records for thumbnail generation...")

        # Create a simple download pool for thumbnails (much lighter than PDFManager)
        import concurrent.futures
        import time

        successful_dirs = []

        def download_and_process_thumbnail(record):
            """Download PDF and generate thumbnails - optimized for speed"""
            try:
                # Validate S3 configuration if source is S3
                download_start = time.time()
                if args.source == 's3':
                    if not hasattr(manager, 'download_bucket') or not manager.download_bucket:
                        raise ValueError(f"S3 download bucket not configured for record {record.hash}")
                    if not hasattr(manager, 'download_client') or not manager.download_client:
                        raise ValueError(f"S3 download client not configured for record {record.hash}")
                    cache_path = manager._download_from_s3(record)
                else:
                    cache_path = manager._download_from_url_with_retries(record)
                download_time = time.time() - download_start
                if not cache_path:
                    tprof(f"record {record.hash}: download failed after {download_time:.2f}s")
                    logging.error(f"Failed to download PDF for {record.hash}")
                    return None

                tprof(f"record {record.hash}: download complete in {download_time:.2f}s")
                # Generate thumbnails directly
                save_dir = setup_output_dirs(record.hash, args.output_dir)
                thumbnail_dir = os.path.join(save_dir, "thumbnails")
                tprof(f"record {record.hash}: starting thumbnail generation")
                thumbnail_paths = generate_pdf_thumbnails(
                    cache_path,
                    thumbnail_dir,
                    args.thumbnail_width,
                    args.thumbnail_pages
                )

                # Clean up PDF cache immediately
                if os.path.exists(cache_path):
                    os.remove(cache_path)

                logging.info(f"Generated {len(thumbnail_paths)} thumbnails for {record.hash} (download: {download_time:.2f}s)")
                return (save_dir, thumbnail_paths, record.hash)

            except Exception as e:
                logging.error(f"Error processing thumbnail for {record.hash}: {e}")

                # Clean up artifacts directory if it was created
                try:
                    if 'save_dir' in locals() and os.path.exists(save_dir) and os.path.isdir(save_dir):
                        logging.info(f"Cleaning up failed thumbnail directory: {save_dir}")
                        shutil.rmtree(save_dir)
                except Exception as cleanup_e:
                    logging.warning(f"Failed to cleanup directory {save_dir}: {cleanup_e}")

                return None

        # Use ThreadPoolExecutor with optimal thread count for thumbnail workload
        # Balance I/O-bound downloads with CPU-bound resize by allowing ~2x download concurrency threads
        eff_workers = max(args.num_download_workers, (args.url_max_concurrent or 1))
        optimal_threads = min(len(records), eff_workers * 2, 32)  # Cap at 32 threads
        tprof(f"db-mode: optimal_threads={optimal_threads} records={len(records)} num_download_workers={args.num_download_workers}")

        first_upload_ts = None
        with concurrent.futures.ThreadPoolExecutor(max_workers=optimal_threads) as executor:
            future_to_record = {executor.submit(download_and_process_thumbnail, record): record for record in records}

            for future in concurrent.futures.as_completed(future_to_record):
                result = future.result()
                if result:
                    save_dir, thumbnail_paths, hash_id = result
                    successful_dirs.append((save_dir, thumbnail_paths, hash_id))
                    # Queue uploads immediately by default to avoid piling up local dirs
                    if args.s3_upload_artifacts and manager.s3_uploader and thumbnail_paths:
                        if first_upload_ts is None:
                            first_upload_ts = time.time()
                        if getattr(args, 'thumb_upload_mode', 'files') == 'tar':
                            hex_subdir = hash_id[:2].lower() if len(hash_id) >= 2 else "00"
                            s3_key = f"{manager.s3_upload_artifacts.rstrip('/')}/{hex_subdir}/{hash_id}/thumbnails.tar"
                            tprof(f"record {hash_id}: queuing S3 tar upload -> {s3_key}")
                            cleanup_cb = None if getattr(args, 'keep_artifacts', False) else ArxivManager.directory_cleanup_callback
                            manager.s3_uploader.queue_upload(
                                key=s3_key,
                                directory_path=os.path.join(save_dir, 'thumbnails'),
                                cleanup_callback=cleanup_cb,
                            )
                            logging.info(f"Queued tar upload for {hash_id}: {s3_key}")
                        else:
                            tprof(f"record {hash_id}: queuing S3 uploads (immediate)")
                            upload_tasks = upload_thumbnails_to_s3(
                                thumbnail_paths,
                                manager.s3_uploader,
                                manager.s3_upload_artifacts,
                                hash_id,
                                cleanup_files=not args.keep_artifacts
                            )
                            logging.info(f"Queued {len(upload_tasks)} thumbnail upload tasks for {hash_id}")

        # All uploads were queued as soon as each record finished; no deferred batch step.

        logging.info(f"Completed thumbnail generation for {len(successful_dirs)}/{len(records)} records")
        if THUMB_PROFILE and manager and getattr(manager, 's3_uploader', None):
            status = manager.s3_uploader.get_status()
            tprof(
                f"final uploader status: queued={status.get('queued')} in_progress={status.get('in_progress')} "
                f"completed={status.get('completed')} failed={status.get('failed')} workers={status.get('workers')}"
            )
        reporter_stop.set()

def handle_embed_only_mode(args: argparse.Namespace, manager: ArxivManager):
    """Handles the logic for --embed_only mode (processing local artifacts)."""
    logging.info("Starting embed-only mode for local artifacts.")
    input_dir = args.output_dir or "artifacts" # In embed_only, output_dir is the input
    output_dir_for_embedded = args.embedded_dir # Where to move/save if keep_artifacts

    os.makedirs(output_dir_for_embedded, exist_ok=True)

    if not manager.embedder:
        logging.error("Embedder not initialized in ArxivManager. Cannot proceed with embed-only mode.")
        return

    artifact_dirs = glob.glob(os.path.join(input_dir, "artifacts_*"))

    if not artifact_dirs:
        logging.warning(f"No artifact directories found in {input_dir}")
        return

    logging.info(f"Found {len(artifact_dirs)} artifact directories to process in {input_dir}")

    for idx, artifact_dir in enumerate(artifact_dirs, 1):
        try:
            hash_id = os.path.basename(artifact_dir).replace("artifacts_", "")
            logging.info(f"Processing {idx}/{len(artifact_dirs)}: {hash_id} from {artifact_dir}")

            # Check if embedding already exists (e.g., in the target embedded_dir or source)
            # This check might need refinement based on where exactly embeddings are stored.
            # For now, assume if it's moved to embedded_dir, it's done.
            target_artifact_path_in_embedded_dir = os.path.join(output_dir_for_embedded, os.path.basename(artifact_dir))
            if os.path.exists(target_artifact_path_in_embedded_dir) and glob.glob(os.path.join(target_artifact_path_in_embedded_dir, "embedding_*.pt")):
                logging.info(f"Embedding already processed and found in {target_artifact_path_in_embedded_dir}. Skipping.")
                if artifact_dir != target_artifact_path_in_embedded_dir and not args.keep_artifacts: # Cleanup source if it's different and not keeping
                     logging.info(f"Deleting original artifact directory after confirming processed: {artifact_dir}")
                     shutil.rmtree(artifact_dir)
                continue

            if glob.glob(os.path.join(artifact_dir, "embedding_*.pt")):
                logging.info(f"Embedding .pt file already exists in source artifact directory: {artifact_dir}")
                if args.keep_artifacts:
                    logging.info(f"Moving to {output_dir_for_embedded}")
                    if os.path.exists(target_artifact_path_in_embedded_dir): # Should not happen if previous check worked
                        shutil.rmtree(target_artifact_path_in_embedded_dir)
                    shutil.move(artifact_dir, target_artifact_path_in_embedded_dir)
                elif artifact_dir != target_artifact_path_in_embedded_dir: # Only delete if not already in target and not keeping
                    logging.info(f"Deleting source artifacts directory as embedding exists: {artifact_dir}")
                    shutil.rmtree(artifact_dir)
                continue

            logging.info(f"Looking for markdown files in: {artifact_dir} (pattern: markdown_*.md) for hash {hash_id}") # Changed to INFO
            if os.path.exists(artifact_dir):
                try:
                    logging.info(f"Contents of '{artifact_dir}' for hash {hash_id}: {os.listdir(artifact_dir)}") # Changed to INFO
                except Exception as e_list_handle:
                    logging.error(f"Could not list contents of '{artifact_dir}' for hash {hash_id}: {e_list_handle}")
            else:
                logging.warning(f"Artifact directory '{artifact_dir}' does not exist when trying to find markdown for hash {hash_id}.")

            final_markdown_files = glob.glob(os.path.join(artifact_dir, "markdown_*.md"))
            if not final_markdown_files:
                logging.warning(f"No final markdown files found in {artifact_dir} for {hash_id}, conversion may be incomplete. Skipping.")
                continue
            main_markdown_file = final_markdown_files[0]
            logging.info(f"Using markdown file: {main_markdown_file} for {hash_id}")

            # Try to determine the original converter from metadata files
            original_converter_type_embed_only = None
            converter_meta_files_embed_only = glob.glob(os.path.join(artifact_dir, "*_converter.json"))
            if converter_meta_files_embed_only:
                try:
                    with open(converter_meta_files_embed_only[0], 'r') as cmf_eo:
                        converter_meta_eo = json.load(cmf_eo)
                    original_converter_type_embed_only = converter_meta_eo.get("converter", "unknown").lower().replace("converter", "")
                    logging.info(f"Determined original converter type as '{original_converter_type_embed_only}' from {converter_meta_files_embed_only[0]} for {hash_id}")
                except Exception as e_eo:
                    logging.warning(f"Could not read converter type from {converter_meta_files_embed_only[0]} for {hash_id}: {e_eo}. Falling back.")

            if not original_converter_type_embed_only: # Fallback if not found in meta
                md_filename_base_eo = os.path.basename(main_markdown_file)
                if md_filename_base_eo.startswith("markdown_") and md_filename_base_eo.endswith(".md"):
                    original_converter_type_embed_only = md_filename_base_eo[len("markdown_"):-len(".md")]
                    logging.info(f"Inferred original converter type as '{original_converter_type_embed_only}' from markdown filename for {hash_id}.")
                else:
                    original_converter_type_embed_only = args.converter # Fallback to current arg if all else fails
                    logging.warning(f"Could not infer converter type for {main_markdown_file}, using current arg '{args.converter}' for {hash_id}.")

            image_files = {}
            img_extensions = ['.jpg', '.jpeg', '.png', '.gif']
            for ext in img_extensions:
                for img_file_path in glob.glob(os.path.join(artifact_dir, f"*{ext}")): # Iterate over full paths
                    # Ensure it's a file and not a directory (like resized_for_embedding)
                    if os.path.isfile(img_file_path):
                        img_filename = os.path.basename(img_file_path)
                        img_id = img_filename.split('.')[0] # Or a more robust way to get ID
                        image_files[img_id] = img_filename # Store filename, relative to artifact_dir

            logging.info(f"Found {len(image_files)} images in {artifact_dir}")

            # Reconstruct OCRResponse-like object
            class OCRPage:
                def __init__(self, page_num, markdown_content):
                    self.page_num = page_num
                    self.markdown = markdown_content

            class OCRResponse:
                def __init__(self, pages_list):
                    self.pages = pages_list

            with open(main_markdown_file, 'r', encoding='utf-8') as f:
                markdown_content = f.read()

            html_cleaner = HtmlTagConverter()
            cleaned_markdown_for_embedding = html_cleaner.clean_html(markdown_content, hash_id)
            ocr_response_obj = OCRResponse([OCRPage(1, cleaned_markdown_for_embedding)])

            source_id, title, url = None, None, None
            meta_path = os.path.join(artifact_dir, "meta.json")
            if os.path.isfile(meta_path):
                with open(meta_path) as fh:
                    meta = json.load(fh)
                source_id, title, url = meta.get("source_id"), meta.get("title"), meta.get("url")
            elif manager.using_db:
                session = manager.Session()
                try:
                    arxiv_record = session.query(TsArxiv).filter(TsArxiv.hash == hash_id).first()
                    if arxiv_record:
                        source_id, title, url = arxiv_record.id, arxiv_record.title, arxiv_record.url
                    else:
                        logging.warning(f"No DB record found for hash {hash_id} in embed_only mode.")
                finally:
                    session.close()

            if not title: title = hash_id # Fallback title

            if manager.using_db and source_id:
                logging.info(f"Attempting to mark record with hash {hash_id} (source_id {source_id}) as 'embedding'...")
                manager._update_record_status(new_status='embedding', record_id=source_id)

            logging.info(f"Embedding with {manager.embedder_type} for {hash_id}")
            embedding, embedding_path = manager.embedder.embed(
                ocr_response_obj,
                image_files, # Pass the dict of image_id: filename
                artifact_dir, # save_dir for embedder is the current artifact_dir
                arxiv_id=hash_id,
                converter_type=original_converter_type_embed_only, # Use determined original converter type
                use_images=not args.text_only and bool(image_files),
                batch_size=manager.embedder_internal_batch_size, # Use manager's configured batch size
                max_image_size=args.max_image_size,
                max_images=args.max_images,
                chunker_type=args.chunker,
                sentence_chunker_on_gpu=args.sentence_chunker_on_gpu,
                keep_artifacts=args.keep_artifacts,
                embed_abstracts=args.embed_abstracts,
            )

            content_list = manager.embedder.last_content_list

            if embedding is not None:
                logging.info(f"Generated embedding for {hash_id}.")
                if manager.using_db and source_id:
                    save_successful = manager._save_chunk_embeddings(hash_id, embedding, content_list, source_id, title, url)
                    if save_successful:
                        manager._update_record_status(new_status='completed', record_id=source_id)
                    else:
                        logging.error(f"Failed to save embeddings for {hash_id} to DB.")
                        manager._update_record_status(new_status='failed', record_id=source_id)
                        # Decide if we should keep or delete artifact_dir on DB save failure
                        if not args.keep_artifacts:
                             logging.info(f"Deleting artifact directory due to DB save failure and not keeping artifacts: {artifact_dir}")
                             shutil.rmtree(artifact_dir)
                        continue # Move to next artifact

                if args.s3_upload_artifacts and manager.s3_uploader:
                    logging.info(f"Queueing directory {artifact_dir} for S3 upload to {args.s3_upload_artifacts}")
                    task_id = manager._queue_artifact_upload(artifact_dir)
                    if task_id:
                        logging.info(f"Queued artifact upload task {task_id} for {artifact_dir}")
                    else:
                        logging.warning(f"S3 upload skipped for artifact {artifact_dir}; no task queued.")
                elif args.keep_artifacts:
                    logging.info(f"Moving processed artifacts from {artifact_dir} to {output_dir_for_embedded}")
                    if os.path.exists(target_artifact_path_in_embedded_dir):
                         shutil.rmtree(target_artifact_path_in_embedded_dir) # Remove if exists to avoid error
                    shutil.move(artifact_dir, target_artifact_path_in_embedded_dir)
                elif not args.keep_artifacts and os.path.exists(artifact_dir): # Ensure it exists before deleting
                    logging.info(f"Deleting source artifact directory as processing is complete and not keeping artifacts: {artifact_dir}")
                    shutil.rmtree(artifact_dir)
            else:
                logging.warning(f"Failed to generate embedding for {hash_id}.")
                if manager.using_db and source_id:
                    manager._update_record_status(new_status='failed', record_id=source_id)
                # Optionally delete artifact_dir if embedding failed and not keeping
                if not args.keep_artifacts and os.path.exists(artifact_dir):
                    logging.info(f"Deleting artifact directory due to embedding failure and not keeping artifacts: {artifact_dir}")
                    shutil.rmtree(artifact_dir)

        except Exception as e:
            logging.exception(f"Error processing artifact directory {artifact_dir}: {e}")
            if manager.using_db and source_id: # Try to mark as failed if we had a source_id
                manager._update_record_status(new_status='failed', record_id=source_id)

def main():
    setup_logging()
    logging.info("Command line: %s", ' '.join(sys.argv))
    # Set the start method to 'spawn' for multiprocessing to avoid CUDA-related deadlocks.
    # This is especially important on Linux where the default is 'fork'.
    try:
        # This must be called before any other multiprocessing-related code.
        multiprocessing.set_start_method('spawn', force=True)
        logging.info("Set multiprocessing start method to 'spawn'.")
    except RuntimeError:
        # It may already be set by another part of the program or in a context
        # where it cannot be changed. This is fine.
        logging.info("Multiprocessing start method already set.")
        pass
    parser = argparse.ArgumentParser(description="Process arXiv papers to generate embeddings.")

    parser.add_argument('--max_session_records', type=int, default=None, help='Maximum total records to process in this session. Default: None (process indefinitely).')
    parser.add_argument('--max_processing_started_age_hours', type=float, default=None,
                        help='Only process records whose processing_started_at timestamp is within this many hours. Default: no filter.')
    parser.add_argument('--min_id', type=int, default=None, help='Minimum database ID to process (inclusive). Useful for parallel processing.')
    parser.add_argument('--max_id', type=int, default=None, help='Maximum database ID to process (inclusive). Useful for parallel processing.')
    parser.add_argument('--source', choices=['s3', 'url'], default='s3', help='Source for PDFs')
    parser.add_argument('--url_throttle_seconds', type=float, default=0, help='Throttle time between URL downloads (seconds)')
    parser.add_argument('--url_max_concurrent', type=int, default=None,
                        help='Maximum concurrent URL downloads. Default auto-selects 4 in --thumbnails_only, else 1.')
    parser.add_argument('--s3_no_url_fallback', action='store_true', default=False,
                        help='When --source s3, do not fall back to downloading from arXiv URL if S3 download fails/invalid.')
    parser.add_argument('--no_db', action='store_true', help='Do not use database to get records')

    parser.add_argument('--arxiv_url', type=str, help='URL of a specific arXiv paper to process (bypasses DB)')
    parser.add_argument('--hash_id', type=str, help='Custom hash ID for the output directory (used with --arxiv_url)')

    parser.add_argument('--text_only', action='store_true', help='Use only text content (no images) for embedding')
    parser.add_argument('--skip_embedding', action='store_true', help='Skip embedding generation (OCR processing only)')
    parser.add_argument('--pdf_only', action='store_true', help='Process PDF to markdown only (no embedding, no model loading)')
    parser.add_argument('--jats_only', action='store_true', help='Process JATS/NXML files from MedPub database (no embedding, no model loading)')
    parser.add_argument('--embed_only', action='store_true', help='Process only embedding generation on existing artifacts (no PDF conversion)')
    parser.add_argument('--thumbnails_only', action='store_true', help='Generate thumbnail screenshots of first 8 pages only (no PDF conversion, no embedding)')
    parser.add_argument('--max_image_size', type=int, default=256, help='Max dimension for images before resizing')
    parser.add_argument('--embedder_internal_batch_size', type=int, default=4, help='Batch size for embedding model inference (default: 4)')
    parser.add_argument('--max_images', type=int, default=200, help='Maximum number of images to include in embedding (default: 200)')
    parser.add_argument('--thumbnail_width', type=int, default=150, help='Width in pixels for generated thumbnails (default: 150)')
    parser.add_argument('--thumbnail_pages', type=int, default=8, help='Number of pages to generate thumbnails for (default: 8)')
    # Thumbnails-only profiling flags
    parser.add_argument('--thumb_profile', action='store_true', help='Enable profiling logs for thumbnails-only workflow')
    parser.add_argument('--thumb_profile_interval', type=int, default=10, help='Interval in seconds for uploader status when profiling')
    parser.add_argument('--thumb_profile_upload_early', action='store_true', help='In DB mode, queue S3 uploads immediately for each record (for experimentation)')
    parser.add_argument('--thumb_upload_mode', type=str, choices=['files','tar'], default='files',
                        help='How to upload thumbnails to S3 in thumbnails-only DB mode: individual files or a tar bundle (default: files)')
    parser.add_argument('--s3_upload_workers', type=int, default=None,
                        help='Override number of S3 upload workers (default: auto; thumbnails-only caps at 12)')
    parser.add_argument('--s3_upload_queue_size', type=int, default=None,
                        help='Override S3 uploader queue size (default: 5000 in thumbnails-only, else 500)')
    parser.add_argument('--s3_upload_timeout_seconds', type=int, default=None,
                        help='Per-upload timeout in seconds for S3 uploader (default: 120)')
    parser.add_argument('--s3_auto_create_bucket', action='store_true', default=False,
                        help='If set, auto-create destination S3 bucket if missing (default: off)')
    parser.add_argument('--output_dir', type=str, default=None, help='Base directory for output artifacts')
    parser.add_argument('--keep_artifacts', action='store_true', help='Keep artifact files after embedding (default: delete them)')
    parser.add_argument('--embedded_dir', type=str, default="artifacts-embedded", help='Directory to save artifacts to when using --keep_artifacts')
    parser.add_argument('--converter', type=str, choices=['mineru', 'mistral', 'pypandoc', 'markitdown', 'jats', 'none'], default='mineru',
                      help='PDF/NXML to markdown converter to use (default: mineru)')

    # MinerU-specific
    parser.add_argument('--mineru_backend', type=str,
                        choices=[
                            'pipeline',
                            'vlm-transformers',
                            'vlm-vllm-engine',
                            'vlm-vllm-async-engine',
                            'vlm-http-client',
                            'vlm-sglang-engine',   # legacy alias
                            'vlm-sglang-client',   # legacy alias
                        ],
                        default='pipeline',
                        help='Backend for MinerU converter (default: pipeline)')
    parser.add_argument('--mineru_server_url', type=str,
                        help='Server URL for vlm-http-client backend')
    parser.add_argument('--mineru_parse_method', type=str,
                        choices=['auto', 'txt', 'ocr'], default='auto',
                        help='Pipeline parse method for MinerU (default: auto)')
    parser.add_argument('--mineru_lang', type=str, default='en',
                        help='Language hint for MinerU OCR (default: en)')

    # Page / preprocessing flags
    parser.add_argument('--first_pages', type=int, metavar='N',
                        help='Process only the first N pages (MinerU only)')
    parser.add_argument('--no_images_output', action='store_true',
                        help='Do not write images or keep image marks in markdown')
    parser.add_argument('--no_tables', action='store_true',
                        help='Skip table model in MinerU pipeline backend')
    parser.add_argument('--no_formula', action='store_true',
                        help='Skip formula model in MinerU pipeline backend')

    parser.add_argument('--chunker', type=str, choices=['sentence', 'paragraph'], default='sentence',
                      help='Text chunking strategy (default: sentence)')
    parser.add_argument('--save_debug_files', action='store_true', help='Save unnecessary debug files')

    parser.add_argument('--embedder', type=str, choices=['gemma3', 'snowflake_siglip2', 'jinav3'], default='snowflake_siglip2',
                      help='Embedding backend to use (default: snowflake_siglip2)')

    parser.add_argument('--no_preload_model', action='store_true',
                      help='Do not preload embedding model at startup (load on demand)')
    parser.add_argument('--sentence_chunker_on_gpu', action='store_true', default=None,
                      help='Run SentenceTransformer model on GPU instead of CPU')
    parser.add_argument('--sentence_chunker_on_cpu', dest='sentence_chunker_on_gpu', action='store_false',
                      help='Force SentenceTransformer model to run on CPU even if CUDA is available')
    parser.add_argument('--process_converted', action='store_true',
                      help='Process records in "converted" state for embedding')
    parser.add_argument('--embed_arxiv_abstracts', action='store_true',
                      help='Embed all abstracts from the ts_arxiv table and save to ts_arxiv_embed_abstract')
    parser.add_argument('--embed_abstracts', action='store_true',
                      help='During converted-record processing, embed the abstract from ts_arxiv and update ts_arxiv_embed_abstract (default: disabled).')
    parser.add_argument('--skip_chunk_embeddings', action='store_true', default=True,
                      help='Skip generating chunk-level embeddings for the full document markdown (default: enabled). Use --no-skip_chunk_embeddings to include chunks.')
    parser.add_argument('--no_skip_chunk_embeddings', dest='skip_chunk_embeddings', action='store_false',
                      help='Alias to explicitly enable chunk embeddings.')

    parser.add_argument('--category', type=str, default=None,
                      help='Filter records to process by this specific category (e.g., cs.LG)')
    parser.add_argument('--min_citation_count', type=int, default=None,
                      help='Process only records with citation_count >= this value')
    parser.add_argument('--priority', action='store_true', help='Process records with priority < 500')
    parser.add_argument('--heartbeat_interval', type=int, default=5,
                      help='Interval in seconds between heartbeat updates (default: 5)')
    parser.add_argument(
        '--local_file', metavar='FILE', nargs='+',
        help='One or more local PDFs/NXMLs. '
             'Examples:\n'
             '  --local_file A.pdf B.pdf C.pdf\n'
             '  --local_file *.pdf\n'
             '  --local_file "foo.pdf,bar.nxml"   ← comma-separated list'
    )
    parser.add_argument('--striphtml', action='store_true', help='Clean HTML from chunk_text and save to ts_arxiv_embed_text_cleaned')
    parser.add_argument('--striphtml_threads', type=int, default=multiprocessing.cpu_count(),
                      help='Number of threads for HTML cleaning in --striphtml mode (default: number of CPU cores)')

    parser.add_argument('--embed_pickle', type=str, metavar='PICKLE_FILE',
                    help='Process a pickle file to embed introduction_text and conclusion_text fields')
    parser.add_argument('--pickle_output', type=str, metavar='OUTPUT_FILE',
                    help='Output file for embedded pickle data (default: input_file with _vectors suffix)')
    parser.add_argument('--pickle_start_index', type=int, default=0,
                    help='Starting index for processing pickle records (default: 0)')
    parser.add_argument('--pickle_count', type=int, default=None,
                    help='Number of records to process from pickle file (default: all remaining)')
    parser.add_argument('--pickle_batch_size', type=int, default=5000,
                    help='Number of records to process before saving a partial file (default: 5000)')
    parser.add_argument('--mineru_conversion_batch_size', type=int, default=5,
                      help='Number of PDFs to process in each MinerU conversion batch (default: 5)')
    parser.add_argument('--abstract_db_batch_size', type=int, default=50,
                        help='Batch size for fetching abstracts from DB for embedding (default: 50)')
    parser.add_argument('--num_download_workers', type=int, default=8,
                        help='Number of parallel download threads (default: 8)')
    parser.add_argument('--source_uri', type=str, default='url',
                        help='Source for documents: "url" or "service://bucket[/prefix/]" for S3 (prefix defaults to "arxiv/")')
    parser.add_argument('--s3_upload_artifacts', type=str, metavar='URI',
                        help='S3 upload URI: "service://bucket/prefix/" (uploads to prefix/{basename}.tar)')
    parser.add_argument(
        '--s3_upload_format',
        choices=['tar', 'markdown'],
        default='tar',
        help='Packaging format for S3 artifact uploads. Default tar; use markdown to upload only the primary markdown file.'
    )
    parser.add_argument(
        '--normalize_embeddings',
        action='store_true',
        help='Normalize existing 768-D embeddings and upsert 256-D vectors into *_srv tables, then exit.',
    )
    parser.add_argument(
        '--normalize_embedding_tables',
        nargs='+',
        metavar='TABLE',
        help='Embedding source tables to normalize (default: ts_arxiv_embed_abstract ts_arxiv_embed_section_text).',
    )
    parser.add_argument(
        '--normalize_embedding_batch_size',
        type=int,
        default=DEFAULT_NORMALIZE_BATCH_SIZE,
        help=f'Batch size for fetching embeddings to normalize (default: {DEFAULT_NORMALIZE_BATCH_SIZE}).',
    )
    parser.add_argument(
        '--normalize_embedding_target_dim',
        type=int,
        default=DEFAULT_NORMALIZE_TARGET_DIM,
        help=f'Target dimensionality for normalized embeddings (default: {DEFAULT_NORMALIZE_TARGET_DIM}).',
    )
    parser.add_argument(
        '--normalize_embedding_tolerance',
        type=float,
        default=DEFAULT_NORMALIZE_TOLERANCE,
        help=f'Tolerance used when detecting zero-norm vectors (default: {DEFAULT_NORMALIZE_TOLERANCE}).',
    )

    # For validate:
    parser.add_argument('--validate_s3', type=str, nargs='?', const='', metavar='URI',
                        help='Validate S3 URI: "service://bucket[/prefix/]" (lists up to 5 items)')

    section_proc_group = parser.add_argument_group('Section Processing from TARs', 'Options to process markdown TARs, extract sections, and embed them.')
    section_proc_group.add_argument('--process_section_tars_dir', type=str, metavar='DIR', help='Input directory of *.tar artifact bundles to process for sections.')
    section_proc_group.add_argument('--section_tars_output_file', type=str, metavar='FILE', help='Output JSONL file for section embeddings.')
    section_proc_group.add_argument('--save_section_tars_to_db', action='store_true', help='Save extracted section text and embeddings to the database.')
    section_proc_group.add_argument('--section_tars_staging', action='store_true', help='Use staging tables for section data in the database.')
    section_proc_group.add_argument('--section_tars_only_introduction', action='store_true', help='Only extract and embed introduction sections, not conclusions.')
    section_proc_group.add_argument('--section_tars_text_only', action='store_true', help='Only extract section text, do not generate embeddings.')
    section_proc_group.add_argument('--section_tars_workers', type=int, default=multiprocessing.cpu_count(), help='Number of worker processes for section processing.')
    section_proc_group.add_argument('--resume_after_index', type=int, default=0, help='Resume processing from this index in the sorted TAR list (0 = start from beginning). Use with output from resume script.')

    staging_group = parser.add_argument_group('Staging Table Options', 'Options to override default table names for staging.')
    staging_group.add_argument('--table_arxiv_embed_text', type=str, help='Name for TsArxivEmbedText table')
    staging_group.add_argument('--table_arxiv_embed_image', type=str, help='Name for TsArxivEmbedImage table')
    staging_group.add_argument('--table_arxiv_embed_text_cleaned', type=str, help='Name for TsArxivEmbedTextCleaned table')
    staging_group.add_argument('--table_arxiv_embed_abstract', type=str, help='Name for TsArxivEmbedAbstract table')
    staging_group.add_argument('--table_arxiv_embed_abstract_jinav3', type=str, help='Name for TsArxivEmbedAbstractJinav3 table')
    staging_group.add_argument('--table_medpub_embed_text', type=str, help='Name for TsMedpubEmbedText table')
    staging_group.add_argument('--table_staging_arxiv_sections', type=str, help='Name for StagingArxivSections table')
    staging_group.add_argument('--table_ts_arxiv_sections', type=str, help='Name for TsArxivSections table')
    staging_group.add_argument('--table_staging_arxiv_embed_section_text', type=str, help='Name for StagingArxivEmbedSectionText table')
    staging_group.add_argument('--table_ts_arxiv_embed_section_text', type=str, help='Name for TsArxivEmbedSectionText table')
    staging_group.add_argument('--table_ts_arxiv_embed_section_text_jinav3', type=str, help='Name for TsArxivEmbedSectionTextJinav3 table')

    args = parser.parse_args()
    logging.info("Parsed args embed_abstracts=%s", args.embed_abstracts)
    # Initialize thumbnails profiling globals from args/env
    global THUMB_PROFILE, THUMB_PROFILE_INTERVAL
    try:
        THUMB_PROFILE = bool(args.thumb_profile or os.environ.get('THUMB_PROFILE') == '1')
        THUMB_PROFILE_INTERVAL = max(1, int(args.thumb_profile_interval))
    except Exception:
        pass
    if THUMB_PROFILE:
        tprof(f"profiling enabled (interval={THUMB_PROFILE_INTERVAL}s)")

    if args.normalize_embeddings:
        table_names = args.normalize_embedding_tables or list(DEFAULT_EMBEDDING_TABLES)
        logging.info(
            "Normalizing embeddings for tables: %s",
            ", ".join(table_names) if table_names else "<none>",
        )
        try:
            normalize_embedding_tables(
                table_names,
                target_dim=args.normalize_embedding_target_dim,
                tolerance=args.normalize_embedding_tolerance,
                batch_size=args.normalize_embedding_batch_size,
            )
        except Exception:
            logging.exception("Embedding normalization failed")
            raise
        return

    # Global safety valve: if URL fallback is disabled, prevent any arxiv.org HTTP in helper utils
    if args.s3_no_url_fallback:
        os.environ['DISABLE_ARXIV_HTTP'] = '1'
        # Belt-and-suspenders: block any requests to arxiv.org at the requests layer
        try:
            import requests
            _orig_request = requests.Session.request
            def _guard_request(self, method, url, *argv, **kwargs):
                if url and 'arxiv.org' in str(url):
                    raise RuntimeError("HTTP access to arxiv.org disabled by s3_no_url_fallback")
                return _orig_request(self, method, url, *argv, **kwargs)
            requests.Session.request = _guard_request
            logging.info("Installed arxiv.org HTTP guard (requests.Session.request patched)")
        except Exception as e:
            logging.warning(f"Could not install arxiv.org HTTP guard: {e}")

    if args.validate_s3 is not None:
        if args.validate_s3 == '':
            raise ValueError("--validate_s3 requires a URI argument like service://bucket/prefix/")

        try:
            uri = args.validate_s3
            service, bucket, prefix = parse_s3_uri(uri)

            mgr = S3ConfigManager()
            client = mgr.get_client(service)
            logging.info(f"Connected to S3 service '{service}' at {mgr.get_config(service)['endpoint']}")

            resp = client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=5)

            if 'Contents' in resp:
                logging.info(f"Accessible directory '{prefix}':")
                for obj in resp['Contents'][:5]:
                    logging.info(f" - {obj['Key']} ({obj['Size']} bytes)")
            else:
                logging.info(f"No files found in '{prefix}', but access successful.")

        except Exception as e:
            logging.error(f"Validation failed: {e}")

        return

    if args.local_file:
        norm = []
        for token in args.local_file:
            # 1) split comma-separated chunks
            for part in token.split(','):
                part = part.strip()
                if not part:
                    continue
                # 2) glob-expand (“*.pdf”, etc.)
                expanded = sorted(glob.glob(part)) or [part]
                norm.extend(expanded)
        args.local_file = norm

    # Define helper function for checking DB viability early
    def should_attempt_db_for_manager(cli_args):
        return (
            not cli_args.no_db and
            (
                (not cli_args.arxiv_url and not cli_args.local_file) or
                cli_args.embed_only or
                cli_args.process_converted or
                cli_args.jats_only or
                cli_args.embed_arxiv_abstracts # Added new mode here
            )
        )

    # Check for mutually exclusive modes
    exclusive_mode_args = {
        '--process_converted': args.process_converted,
        '--embed_arxiv_abstracts': args.embed_arxiv_abstracts,
        '--embed_only': args.embed_only,
        '--jats_only': args.jats_only,
        '--arxiv_url': args.arxiv_url,
        '--local_file': args.local_file,
        '--pdf_only': args.pdf_only,
        '--striphtml': args.striphtml,
        '--embed_pickle': args.embed_pickle,
        '--process_section_tars_dir': args.process_section_tars_dir
    }

    selected_exclusive_modes = [name for name, active in exclusive_mode_args.items() if active]

    if len(selected_exclusive_modes) > 1:
        logging.error(f"Error: Multiple exclusive processing modes selected: {', '.join(selected_exclusive_modes)}. Please choose only one.")
        return
    elif args.embed_arxiv_abstracts and args.skip_embedding:
        logging.error("Error: --embed_arxiv_abstracts cannot be used with --skip_embedding.")
        return
    elif args.embed_arxiv_abstracts and not should_attempt_db_for_manager(args): # Custom helper to check if DB is viable
        logging.error("Error: --embed_arxiv_abstracts requires database access. Please ensure DB is configured and not using --no_db.")
        return

    if args.embed_pickle:
        if not os.path.exists(args.embed_pickle):
            logging.error(f"Error: Pickle file does not exist: {args.embed_pickle}")
            return

        if args.skip_embedding:
            logging.error("Error: --embed_pickle cannot be used with --skip_embedding.")
            return

        # Set default output file if not specified
        if not args.pickle_output:
            base_name = os.path.splitext(args.embed_pickle)[0]
            args.pickle_output = f"{base_name}_vectors.pkl"
            logging.info(f"Using default output file: {args.pickle_output}")

        # Validate start index and count
        if args.pickle_start_index < 0:
            logging.error("Error: --pickle_start_index must be non-negative.")
            return

        if args.pickle_count is not None and args.pickle_count <= 0:
            logging.error("Error: --pickle_count must be positive.")
            return

        logging.info("Pickle embedding mode: SentenceTransformer model loading disabled")

    # Validate striphtml_threads
    if args.striphtml and args.striphtml_threads <= 0:
        logging.error("Error: --striphtml_threads must be a positive integer.")
        return
    if args.striphtml:
        logging.info(f"Using {args.striphtml_threads} threads for HTML cleaning (CPU cores: {multiprocessing.cpu_count()})")

    if args.local_file and not args.thumbnails_only:
        persistent_conv = None          # stays in VRAM
        for idx, path in enumerate(args.local_file, 1):
            if not os.path.isfile(path):
                logging.error(f"[{idx}/{len(args.local_file)}] ✗ {path} is not a file")
                continue

            file_ext  = os.path.splitext(path)[1].lower()
            hash_id   = os.path.basename(path).split('.')[0]
            out_dir   = args.output_dir or 'output'
            conv_type = 'jats' if file_ext == '.nxml' else (args.converter or 'mineru')

            logging.info(f"[{idx}/{len(args.local_file)}] ► {path}  (converter={conv_type})")

            cfg = {
                'hash'                 : hash_id,
                'output_dir'           : out_dir,
                'converter_type'       : conv_type,
                'skip_embedding'       : True,
                'arxiv_id'             : hash_id,
                'source_id': None,
                'title': hash_id,
                'url': None,
                'persistent_converter': None,
                'mineru_first_pages': args.first_pages,
                'mineru_backend':      args.mineru_backend,
                'mineru_server_url':   args.mineru_server_url,
                'mineru_parse_method': args.mineru_parse_method,
                'mineru_lang':         args.mineru_lang,
            }

            # run
            t0 = time.perf_counter()
            process_arxiv_document(hash_id, path, cfg)
            dt = time.perf_counter() - t0
            logging.info("[%.0f/%d] ⏱️  end-to-end %.2f s  (%s)",
                        idx, len(args.local_file), dt, os.path.basename(path))

            # stash the converter after the first successful init
            if conv_type == 'mineru' and persistent_conv is None:
                persistent_conv = cfg['persistent_converter'] or persistent_conv

        logging.info("✓ All local files processed")
        return

    if args.pdf_only:
        args.skip_embedding = True
        args.no_preload_model = True
        logging.info("PDF-only mode: Embedding generation and model loading disabled")

    if args.jats_only:
        args.skip_embedding = True
        args.no_preload_model = True
        args.converter = 'jats'  # Force JATS converter
        logging.info("JATS-only mode: Processing MedPub JATS files, embedding generation and model loading disabled")

    if args.embed_only:
        args.pdf_only = False
        args.jats_only = False
        args.no_preload_model = False
        logging.info("Embed-only mode: Skipping PDF conversion, only generating embeddings")

    # Determine if a database connection is intended for ArxivManager
    # ArxivManager will use DB if not --no_db, and not processing a single URL/local_file,
    # OR if --embed_only, --process_converted, --jats_only or --embed_arxiv_abstracts is used.
    db_url_obj_for_manager = None

    if should_attempt_db_for_manager(args):
        required_env_vars = ['POSTGRES_HOST', 'POSTGRES_PORT', 'POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_DB']
        missing_vars = [var for var in required_env_vars if var not in os.environ]
        if missing_vars:
            logging.warning(f"Missing PostgreSQL environment variables: {', '.join(missing_vars)}. Database operations will be disabled for ArxivManager.")
        else:
            try:
                db_url_obj_for_manager = URL.create(
                    drivername='postgresql+psycopg2',
                    username=os.environ['POSTGRES_USER'],
                    password=os.environ['POSTGRES_PASSWORD'],
                    host=os.environ['POSTGRES_HOST'],
                    port=int(os.environ['POSTGRES_PORT']),
                    database=os.environ['POSTGRES_DB']
                )
                logging.info(f"Database URL configured for ArxivManager: {db_url_obj_for_manager.render_as_string(hide_password=True)}")

                # Perform an initial database table check if DB URL is configured
                logging.info("Performing initial database table check...")
                initial_engine = create_db_engine(db_url_obj_for_manager)
                if initial_engine:
                    try:
                        check_database_tables(initial_engine)
                    except Exception as e_check:
                        logging.error(f"Error during initial database table check: {e_check}")
                    finally:
                        initial_engine.dispose() # Dispose of the temporary engine
                else:
                    logging.error("Failed to create engine for initial database check.")

            except Exception as e:
                logging.exception(f"Error during initial database setup or check: {e}. ArxivManager DB operations may be affected.")
                db_url_obj_for_manager = None # Ensure manager doesn't try to use a faulty setup

    else:
        logging.info("Database operations not configured or not required for ArxivManager based on CLI arguments.")

    # Always create ArxivManager using the (possibly None) db_url_obj_for_manager
    manager = ArxivManager(
        db_url=db_url_obj_for_manager, # Pass the SQLAlchemy URL object or None
        source=args.source,
        source_uri=args.source_uri,
        # internal_batch_size=1000, # Removed to use class default of 100
        url_throttle_seconds=args.url_throttle_seconds,
        url_max_concurrent=args.url_max_concurrent,
        s3_no_url_fallback=args.s3_no_url_fallback,
        s3_upload_workers=args.s3_upload_workers,
        s3_upload_queue_size=args.s3_upload_queue_size,
        s3_upload_timeout_seconds=args.s3_upload_timeout_seconds,
        s3_auto_create_bucket=args.s3_auto_create_bucket,
        converter_type=args.converter,
        text_only=args.text_only,
        skip_embedding=args.skip_embedding,
        max_image_size=args.max_image_size,
        batch_size=args.embedder_internal_batch_size, # Renamed from batch_size_embedder
        max_images=args.max_images,
        chunker_type=args.chunker,
        output_dir=args.output_dir,
        use_s3=(args.source == 's3' or args.s3_upload_artifacts is not None),
        s3_upload_artifacts=args.s3_upload_artifacts,
        s3_upload_format=args.s3_upload_format,
        preload_model=not args.no_preload_model,
        sentence_chunker_on_gpu=args.sentence_chunker_on_gpu,
        pdf_only=args.pdf_only,
        jats_only=args.jats_only,
        embed_only=args.embed_only,
        thumbnails_only=args.thumbnails_only,
        embedder_type=args.embedder,
        save_debug_files=args.save_debug_files,
        keep_artifacts=args.keep_artifacts,
        category_filter=args.category,
        priority_mode=args.priority,
        min_citation_count=args.min_citation_count,
        heartbeat_interval=args.heartbeat_interval,
        is_abstract_embedding_mode=args.embed_arxiv_abstracts,
        is_strip_html_mode=args.striphtml,
        is_pickle_embedding_mode=args.embed_pickle is not None,
        # ── MinerU extras ─────────────────────────────
        mineru_backend=args.mineru_backend,
        mineru_server_url=args.mineru_server_url,
        mineru_parse_method=args.mineru_parse_method,
        mineru_lang=args.mineru_lang,
        mineru_first_pages=args.first_pages,
        mineru_no_images_output=args.no_images_output,
        mineru_table_enable=not args.no_tables,
        mineru_formula_enable=not args.no_formula,
        batch_size_pdf=args.mineru_conversion_batch_size, # Renamed from pdf_batch_size
        num_download_workers=args.num_download_workers,
        table_arxiv_embed_text=args.table_arxiv_embed_text,
        table_arxiv_embed_image=args.table_arxiv_embed_image,
        table_arxiv_embed_text_cleaned=args.table_arxiv_embed_text_cleaned,
        table_arxiv_embed_abstract=args.table_arxiv_embed_abstract,
        table_arxiv_embed_abstract_jinav3=args.table_arxiv_embed_abstract_jinav3,
        table_medpub_embed_text=args.table_medpub_embed_text,
        table_staging_arxiv_sections=args.table_staging_arxiv_sections,
                table_ts_arxiv_sections=args.table_ts_arxiv_sections,
                table_staging_arxiv_embed_section_text=args.table_staging_arxiv_embed_section_text,
                table_ts_arxiv_embed_section_text=args.table_ts_arxiv_embed_section_text,
                table_ts_arxiv_embed_section_text_jinav3=args.table_ts_arxiv_embed_section_text_jinav3,
                is_section_tars_mode=args.process_section_tars_dir is not None,
                max_processing_started_age_hours=args.max_processing_started_age_hours,
                embed_abstracts=args.embed_abstracts,
                skip_chunk_embeddings=args.skip_chunk_embeddings,
            )

    try:
        if args.embed_pickle:  # Add this condition
            logging.info(f"Starting pickle embedding mode")
            logging.info(f"Input file: {args.embed_pickle}")
            logging.info(f"Output file: {args.pickle_output}")
            logging.info(f"Start index: {args.pickle_start_index}")
            logging.info(f"Count: {args.pickle_count or 'all remaining'}")

            manager.process_pickle_embeddings(
                pickle_file=args.embed_pickle,
                output_file=args.pickle_output,
                start_index=args.pickle_start_index,
                count=args.pickle_count,
                batch_save_size=args.pickle_batch_size
            )
        elif args.process_converted: # Prioritize this if specified
            target_status = manager._converted_status_value()
            logging.info(f"Processing records in '{target_status}' state (from S3 if applicable) for embedding.")
            manager.process_converted_records(max_session_records=args.max_session_records)
        elif args.process_section_tars_dir:
            logging.info("Starting section processing from TARs mode.")
            manager.process_section_tars(
                tar_dir=args.process_section_tars_dir,
                output_jsonl=args.section_tars_output_file,
                save_to_db=args.save_section_tars_to_db,
                use_staging=args.section_tars_staging,
                num_workers=args.section_tars_workers,
                only_introduction=args.section_tars_only_introduction,
                text_only=args.section_tars_text_only,
                resume_after_index=args.resume_after_index
            )
        elif args.embed_arxiv_abstracts:
            logging.info("Starting embedding of arXiv abstracts from database.")
            manager.process_arxiv_abstracts(batch_size=args.abstract_db_batch_size) # Use new specific arg
        elif args.embed_only: # Handle local embed_only if not processing 'converted' state
            handle_embed_only_mode(args, manager)
        elif args.thumbnails_only:
            handle_thumbnails_only_mode(args, manager)
        elif args.jats_only:
            logging.info("Processing MedPub JATS records from database")
            manager.process_medpub_records(max_session_records=args.max_session_records)
        elif args.arxiv_url:
            logging.info(f"Processing single URL: {args.arxiv_url}")
            manager.process_url(args.arxiv_url, hash_id=args.hash_id)
        elif args.striphtml:
            logging.info("Starting HTML stripping process...")
            # Assuming strip_html_from_chunks takes a parameter for DB fetch batching,
            # using max_session_records here, or it might need its own CLI arg.
            # For now, this matches other similar calls.
            manager.strip_html_from_chunks(batch_size=args.max_session_records, num_threads=args.striphtml_threads)
        elif not args.embed_only:
            if manager.using_db:
                logging.info(f"Processing pending records. Max session records: {args.max_session_records or 'unlimited'}.")

                # Use enhanced processing that supports both batch and individual processing
                if args.converter == "mineru":
                    logging.info("Using MinerU with enhanced batch processing")
                    manager.start_processing_with_batching(max_session_records=args.max_session_records)
                else:
                    logging.info(f"Using {args.converter} converter with standard processing")
                    manager.start_processing(max_session_records=args.max_session_records)
            else:
                logging.error("Error: Either specify specific processing mode or configure database access")
                logging.error("Database access requires environment variables: POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB")

        if hasattr(manager, 'embedder') and manager.embedder is not None:
            logging.info(f"Cleaning up {manager.embedder_type} embedder resources...")
            if torch.cuda.is_available():
                memory_before = get_gpu_memory_info()
                logging.info(f"GPU memory before {manager.embedder_type} cleanup:")
                logging.info(f"  Used: {memory_before['used_memory_gb']} GB")
                logging.info(f"  Allocated: {memory_before['memory_allocated_gb']} GB")

            del manager.embedder
            if hasattr(manager, 'model') and manager.model is not None:
                del manager.model
            if hasattr(manager, 'processor') and manager.processor is not None:
                del manager.processor

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                memory_after = get_gpu_memory_info()
                logging.info(f"GPU memory after {manager.embedder_type} cleanup (keeping SentenceTransformer):")
                logging.info(f"  Used: {memory_after['used_memory_gb']} GB")
                logging.info(f"  Allocated: {memory_after['memory_allocated_gb']} GB")
                logging.info(f"  Memory freed: {memory_before['memory_allocated_gb'] - memory_after['memory_allocated_gb']} GB")
                logging.info(f"  SentenceTransformer model remains in memory: {memory_after['memory_allocated_gb']} GB")
    except KeyboardInterrupt:
        logging.info("Interrupted by user. Shutting down gracefully...")
    finally:
        # Ensure proper shutdown
        if 'manager' in locals():
            manager.shutdown()

if __name__ == '__main__':
    import glob
    main()
