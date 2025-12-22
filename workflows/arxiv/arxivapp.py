"""Minimal MinerU-only PDF processing pipeline.

This module intentionally supports a very small subset of the original
`arxivapp.py` functionality: download PDFs from an S3-compatible bucket,
run MinerU 2.6.x to produce markdown (optionally stripping images), upload
that markdown to another bucket, and update `ts_arxiv` statuses. There is
no embedding, HTTP download fallback, or converter switching.
"""

from __future__ import annotations

import argparse
import configparser
import json
import logging
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional

import boto3
from botocore.config import Config
import psycopg2
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker

from db_models import TsArxiv
from s3uploader import BackgroundS3Uploader
from utils import setup_output_dirs

try:
    from mineru_converter import MineruConverter
except ImportError as exc:  # pragma: no cover - deliberate hard failure
    raise SystemExit(
        "MinerU converter is required for minimal.py; install its dependencies first."
    ) from exc


os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


@dataclass
class WorkItem:
    """Detached view of a ts_arxiv record that we plan to process."""

    id: int
    paper_id: str
    hash: str
    title: Optional[str]
    url: Optional[str]


def _strip_markdown_images(markdown_text: str) -> str:
    """Replace markdown image tags with placeholders."""

    import re

    pattern = re.compile(r"!\[(?P<alt>.*?)\]\([^)]*\)")

    def repl(match: re.Match[str]) -> str:
        alt_text = match.group("alt").strip()
        return f"[Image: {alt_text}]" if alt_text else "[Image]"

    return pattern.sub(repl, markdown_text)


def parse_s3_uri(uri: str) -> tuple[str, str, str]:
    """Return (service, bucket, prefix) for rclone-style URIs."""

    if "://" not in uri:
        raise ValueError("S3 URI must look like service://bucket/prefix/")
    service_part, path_part = uri.split("://", 1)
    if not path_part:
        raise ValueError("S3 URI missing bucket")
    bucket, _, prefix = path_part.partition("/")
    if not bucket:
        raise ValueError("S3 URI missing bucket name")
    prefix = prefix.rstrip("/")
    return service_part or "s3", bucket, prefix


def _build_db_url_from_env() -> URL:
    required = {
        "POSTGRES_HOST",
        "POSTGRES_PORT",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
    }
    missing = [env for env in required if not os.environ.get(env)]
    if missing:
        raise SystemExit(
            f"Missing required env vars for DB connection: {', '.join(missing)}")
    return URL.create(
        drivername="postgresql+psycopg2",
        username=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        host=os.environ["POSTGRES_HOST"],
        port=int(os.environ["POSTGRES_PORT"]),
        database=os.environ["POSTGRES_DB"],
    )


def create_db_engine(db_url: URL):
    """Create a SQLAlchemy engine that reuses a psycopg2 connection factory."""

    def direct_creator():  # pragma: no cover - simple wrapper
        return psycopg2.connect(
            user=db_url.username,
            password=db_url.password,
            host=db_url.host,
            port=db_url.port,
            dbname=db_url.database,
            connect_timeout=30,
        )

    return create_engine(
        db_url,
        creator=direct_creator,
        future=True,
        pool_size=10,
        max_overflow=10,
        pool_recycle=1800,
    )


class DatabaseClient:
    """Very small helper for reserving and updating ts_arxiv rows."""

    def __init__(self, engine, status_suffix: str):
        self._Session = sessionmaker(bind=engine)
        self._status_suffix = status_suffix

    def fetch_pending(self, limit: int, min_citations: Optional[int]) -> List[WorkItem]:
        session = self._Session()
        try:
            query = session.query(TsArxiv).filter(
                TsArxiv.processing_status == "pending")
            if min_citations is not None:
                query = query.filter(TsArxiv.citation_count >= min_citations)
            rows = (
                query.order_by(TsArxiv.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
                .all()
            )
            if not rows:
                session.commit()
                return []
            now = datetime.now(timezone.utc)
            work_items: List[WorkItem] = []
            for row in rows:
                row.processing_status = "processing"
                row.processing_started_at = now
                safe_hash = row.hash or row.paper_id.replace("/", "_")
                work_items.append(
                    WorkItem(
                        id=row.id,
                        paper_id=row.paper_id,
                        hash=safe_hash,
                        title=row.title,
                        url=row.url,
                    )
                )
            session.commit()
            return work_items
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def mark_converted(self, record_id: int) -> None:
        self._update_status(record_id, self._converted_status())

    def mark_failed(self, record_id: int) -> None:
        self._update_status(record_id, "failed")

    def _converted_status(self) -> str:
        if self._status_suffix:
            return f"converted{self._status_suffix}"
        return "converted"

    def _update_status(self, record_id: int, status: str) -> None:
        session = self._Session()
        try:
            row = session.get(TsArxiv, record_id)
            if row is None:
                logging.warning(
                    "Record %s disappeared before status update", record_id)
                session.rollback()
                return
            row.processing_status = status
            session.commit()
            logging.info("Record %s marked as %s", row.paper_id, status)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


class S3ConfigManager:
    """Read rclone-compatible credentials and vend boto3 clients."""

    def __init__(self, conf_path: str):
        self._conf_path = os.path.expanduser(conf_path)
        if not os.path.isfile(self._conf_path):
            raise FileNotFoundError(
                f"rclone config not found at {self._conf_path}")
        parser = configparser.ConfigParser()
        parser.read(self._conf_path)
        self._configs: Dict[str, Dict[str, str]] = {}
        for section in parser.sections():
            if parser.get(section, "type", fallback="") != "s3":
                continue
            self._configs[section] = dict(parser[section])
        if not self._configs:
            raise RuntimeError("No S3 sections detected in rclone config")

    def get_config(self, service: str) -> Dict[str, str]:
        if service not in self._configs:
            raise ValueError(
                f"Unknown S3 service '{service}' in rclone config")
        return self._configs[service]

    def create_client(self, service: str) -> boto3.client:
        cfg = self.get_config(service)
        signature = "s3" if cfg.get("v2_auth") == "true" else "s3v4"
        if cfg.get("provider") == "SeaweedFS":
            signature = "s3v4"
        client_cfg = Config(
            connect_timeout=120,
            read_timeout=120,
            retries={"max_attempts": 3, "mode": "standard"},
            signature_version=signature,
            s3={"addressing_style": "path"},
            max_pool_connections=50,
        )
        session = boto3.session.Session()
        return session.client(
            "s3",
            endpoint_url=cfg.get("endpoint"),
            aws_access_key_id=cfg.get("access_key_id"),
            aws_secret_access_key=cfg.get("secret_access_key"),
            region_name=cfg.get("region"),
            config=client_cfg,
        )


class S3Downloader:
    """Download PDFs from a fixed bucket/prefix without HTTP fallback."""

    def __init__(self, client, bucket: str, prefix: str, cache_dir: str):
        self._client = client
        self._bucket = bucket
        self._prefix = prefix.rstrip("/") + "/" if prefix else ""
        self._cache_dir = cache_dir
        os.makedirs(self._cache_dir, exist_ok=True)

    def fetch(self, item: WorkItem) -> str:
        cache_path = os.path.join(self._cache_dir, f"{item.hash}.pdf")
        if os.path.isfile(cache_path) and self._is_valid_pdf(cache_path):
            return cache_path
        for ext in (".pdf", ".jpg"):
            key = f"{self._prefix}{item.hash}{ext}"
            logging.info("Downloading %s from bucket %s", key, self._bucket)
            try:
                tmp_path = cache_path + ".part"
                self._client.download_file(self._bucket, key, tmp_path)
                os.replace(tmp_path, cache_path)
            except Exception as exc:
                logging.warning("Download failed for %s: %s", key, exc)
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
                continue
            if self._is_valid_pdf(cache_path):
                return cache_path
            logging.warning("Downloaded %s but validation failed", key)
            os.remove(cache_path)
        raise RuntimeError(f"Unable to fetch PDF for {item.paper_id} from S3")

    @staticmethod
    def _is_valid_pdf(path: str) -> bool:
        try:
            with open(path, "rb") as fh:
                return fh.read(4) == b"%PDF"
        except OSError:
            return False


class MineruProcessor:
    """Convert PDFs into markdown using a single persistent MinerU instance."""

    def __init__(
        self,
        output_dir: str,
        *,
        backend: str,
        lang: str,
        parse_method: str,
        first_pages: Optional[int],
        no_images_output: bool,
        table_enable: bool,
        formula_enable: bool,
        save_debug_files: bool,
    ):
        self._output_dir = output_dir
        os.makedirs(self._output_dir, exist_ok=True)
        self._backend = backend
        self._lang = lang
        self._parse_method = parse_method
        self._first_pages = first_pages
        self._no_images_output = no_images_output
        self._table_enable = table_enable
        self._formula_enable = formula_enable
        self._converter = MineruConverter(
            save_debug_files=save_debug_files,
            batch_temp_dir=os.path.join(self._output_dir, "batch_temp"),
        )

    def convert(self, item: WorkItem, pdf_path: str) -> tuple[str, str]:
        save_dir = setup_output_dirs(item.hash, self._output_dir)
        response = self._converter.convert(
            pdf_path,
            backend=self._backend,
            lang=self._lang,
            parse_method=self._parse_method,
            start_page_id=0,
            end_page_id=(self._first_pages - 1) if self._first_pages else None,
            formula_enable=self._formula_enable,
            table_enable=self._table_enable,
            output_images=not self._no_images_output,
        )
        if not getattr(response, "success", True):
            raise RuntimeError(f"MinerU reported failure for {item.paper_id}")
        self._converter.save_response(save_dir)
        markdown = self._converter.markdown or ""
        if self._no_images_output:
            markdown = _strip_markdown_images(markdown)
            saved_images: Dict[str, str] = {}
        else:
            saved_images = self._converter.extract_images(
                save_dir, item.paper_id)
            if saved_images:
                markdown = self._converter.get_markdown(saved_images)
        markdown_path = os.path.join(save_dir, "markdown_mineru.md")
        cleaned = markdown.encode("utf-8", errors="ignore").decode("utf-8")
        with open(markdown_path, "w", encoding="utf-8") as fh:
            fh.write(cleaned)
        meta = {
            "source_id": item.id,
            "paper_id": item.paper_id,
            "title": item.title or item.paper_id,
            "url": item.url,
        }
        with open(os.path.join(save_dir, "meta.json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2)
        return save_dir, markdown_path


class ArtifactUploader:
    """Queue markdown uploads and handle cleanup + DB status updates."""

    def __init__(
        self,
        uploader: BackgroundS3Uploader,
        bucket: str,
        prefix: str,
        db: DatabaseClient,
        keep_artifacts: bool,
    ):
        self._uploader = uploader
        self._bucket = bucket
        self._prefix = prefix.rstrip("/")
        self._db = db
        self._keep_artifacts = keep_artifacts

    def enqueue_markdown(
        self,
        item: WorkItem,
        artifact_dir: str,
        markdown_path: str,
        cached_pdf: str,
    ) -> None:
        base_name = os.path.basename(artifact_dir.rstrip(os.sep))
        key_suffix = f"{base_name}.md"
        key = f"{self._prefix}/{key_suffix}" if self._prefix else key_suffix
        metadata = {
            "source_id": str(item.id),
            "paper_id": item.paper_id,
            "converter": "mineru",
        }
        extra_args = {
            "ContentType": "text/markdown; charset=utf-8",
            "Metadata": metadata,
        }
        logging.info("Queueing upload for %s -> %s", item.paper_id, key)
        self._uploader.queue_upload(
            bucket=self._bucket,
            key=key,
            file_path=markdown_path,
            cleanup_callback=self._build_cleanup(
                markdown_path, artifact_dir, cached_pdf, item.id),
            extra_args=extra_args,
        )

    def _build_cleanup(
        self,
        markdown_path: str,
        artifact_dir: str,
        cached_pdf: str,
        record_id: int,
    ):
        def _callback(task: Dict[str, str], success: bool) -> None:
            if success:
                self._db.mark_converted(record_id)
                if not self._keep_artifacts:
                    for path in (markdown_path, cached_pdf):
                        self._safe_remove(path)
                    if os.path.isdir(artifact_dir):
                        shutil.rmtree(artifact_dir, ignore_errors=True)
            else:
                logging.error("Upload failed for record %s", record_id)
                self._db.mark_failed(record_id)
        return _callback

    @staticmethod
    def _safe_remove(path: str) -> None:
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            logging.warning("Failed to remove %s: %s", path, exc)

    def wait_for_completion(self) -> None:
        self._uploader.wait_for_completion()
        self._uploader.shutdown(wait=False)


class MinimalMineruPipeline:
    def __init__(self, args: argparse.Namespace):
        db_url = _build_db_url_from_env()
        engine = create_db_engine(db_url)
        status_suffix = str(args.first_pages) if args.first_pages else ""
        self._db = DatabaseClient(engine, status_suffix)

        service_cfg = S3ConfigManager(args.rclone_config)

        download_service, download_bucket, download_prefix = parse_s3_uri(
            args.source_uri)
        download_client = service_cfg.create_client(download_service)
        self._downloader = S3Downloader(
            download_client, download_bucket, download_prefix, args.cache_dir)

        upload_service, upload_bucket, upload_prefix = parse_s3_uri(
            args.s3_upload_artifacts)
        upload_cfg = service_cfg.get_config(upload_service)
        worker_count = args.s3_upload_workers or 8
        queue_size = args.s3_upload_queue_size or 200
        uploader = BackgroundS3Uploader(
            endpoint_url=upload_cfg.get("endpoint"),
            bucket=upload_bucket,
            aws_access_key_id=upload_cfg.get("access_key_id"),
            aws_secret_access_key=upload_cfg.get("secret_access_key"),
            num_workers=worker_count,
            max_queue_size=queue_size,
            upload_timeout_seconds=args.s3_upload_timeout,
            auto_create_bucket=args.s3_auto_create_bucket,
        )
        if args.s3_upload_format.lower() != "markdown":
            raise ValueError(
                "minimal.py only supports --s3-upload-format markdown")
        self._uploader = ArtifactUploader(
            uploader, upload_bucket, upload_prefix, self._db, args.keep_artifacts)

        self._processor = MineruProcessor(
            args.output_dir,
            backend=args.mineru_backend,
            lang=args.mineru_lang,
            parse_method=args.mineru_parse_method,
            first_pages=args.first_pages,
            no_images_output=args.no_images_output,
            table_enable=not args.no_tables,
            formula_enable=not args.no_formula,
            save_debug_files=args.save_debug_files,
        )

        self._batch_size = args.batch_size
        self._limit = args.limit
        self._min_citations = args.min_citation_count
        self._keep_artifacts = args.keep_artifacts

    def run(self) -> None:
        processed = 0
        try:
            while self._limit is None or processed < self._limit:
                remaining = self._limit - processed if self._limit is not None else self._batch_size
                batch_target = min(
                    self._batch_size, remaining) if self._limit is not None else self._batch_size
                work_items = self._db.fetch_pending(
                    batch_target, self._min_citations)
                if not work_items:
                    logging.info("No more pending records found. Stopping.")
                    break
                for item in work_items:
                    if self._limit is not None and processed >= self._limit:
                        break
                    try:
                        pdf_path = self._downloader.fetch(item)
                        artifact_dir, markdown_path = self._processor.convert(
                            item, pdf_path)
                        self._uploader.enqueue_markdown(
                            item, artifact_dir, markdown_path, pdf_path)
                        processed += 1
                        logging.info(
                            "Queued %s for upload (%d processed).", item.paper_id, processed)
                    except Exception as exc:
                        logging.exception(
                            "Failed to process %s: %s", item.paper_id, exc)
                        self._db.mark_failed(item.id)
                        continue
        finally:
            logging.info("Waiting for outstanding uploads to finish...")
            self._uploader.wait_for_completion()


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Minimal MinerU PDF-only pipeline")
    parser.add_argument("--source-uri", required=True,
                        help="S3 URI to download PDFs from (service://bucket/prefix)")
    parser.add_argument(
        "--s3-upload-artifacts",
        required=True,
        help="S3 URI for markdown uploads (service://bucket/prefix)",
    )
    parser.add_argument("--output-dir", default="artifacts",
                        help="Where to store temporary artifacts")
    parser.add_argument("--cache-dir", default=".minimal-cache",
                        help="Cache for downloaded PDFs")
    parser.add_argument(
        "--s3-upload-format",
        default="markdown",
        choices=["markdown"],
        help="Upload format (markdown only in this minimal pipeline)",
    )
    parser.add_argument("--batch-size", type=int, default=10,
                        help="Number of DB rows to lock per iteration")
    parser.add_argument("--limit", type=int,
                        help="Optional max number of documents to process")
    parser.add_argument("--min-citation-count", type=int,
                        help="Only process rows with at least this many citations")
    parser.add_argument("--first-pages", type=int,
                        help="Only process the first N pages with MinerU")
    parser.add_argument("--no-images-output", action="store_true",
                        help="Strip image references from markdown output")
    parser.add_argument("--no-tables", action="store_true",
                        help="Disable table model inside MinerU pipeline backend")
    parser.add_argument("--no-formula", action="store_true",
                        help="Disable formula model inside MinerU pipeline backend")
    parser.add_argument("--mineru-backend", choices=[
                        "pipeline", "vlm-transformers", "vlm-vllm-engine"], default="pipeline")
    parser.add_argument("--mineru-lang", default="en")
    parser.add_argument("--mineru-parse-method",
                        choices=["auto", "txt", "ocr"], default="auto")
    parser.add_argument("--save-debug-files", action="store_true")
    parser.add_argument("--keep-artifacts", action="store_true",
                        help="Do not delete local artifacts after upload")
    parser.add_argument("--s3-upload-workers", type=int,
                        help="Background uploader worker threads")
    parser.add_argument("--s3-upload-queue-size", type=int,
                        help="Background uploader queue size")
    parser.add_argument("--s3-upload-timeout",
                        dest="s3_upload_timeout", type=int, default=120)
    parser.add_argument("--s3-auto-create-bucket", action="store_true")
    parser.add_argument("--rclone-config",
                        default="~/.config/rclone/rclone.conf")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
    )
    return parser


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(message)s",
        stream=sys.stdout,
    )


def main() -> None:
    parser = _build_arg_parser()
    args = parser.parse_args()
    _configure_logging(args.log_level)
    pipeline = MinimalMineruPipeline(args)
    pipeline.run()


if __name__ == "__main__":  # pragma: no cover
    main()
