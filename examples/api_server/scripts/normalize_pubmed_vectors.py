#!/usr/bin/env python3
"""Utility to truncate PubMed embeddings to 256 dimensions and normalize them."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import multiprocessing
import os
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from itertools import repeat
from pathlib import Path
from typing import Dict, Iterator, List, Sequence, Tuple

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector
import struct
import numpy as np

DEFAULT_BATCH_SIZE = 500
DEFAULT_TOLERANCE = 1e-6
DEFAULT_TARGET_DIM = 256
DEFAULT_SNAPSHOT_DIR = Path("snapshots")
DEFAULT_SNAPSHOT_CHUNK_SIZE = 2000
DEFAULT_INPUT_MODE = "auto"
DEFAULT_PROGRESS_INTERVAL = 5000
DEFAULT_WORKERS = min(8, max(1, os.cpu_count() or 1))
SNAPSHOT_VERSION = 1


@dataclass(frozen=True)
class TableConfig:
    source_table: str
    target_table: str
    id_column: str
    vector_columns: Sequence[str]

    @property
    def cursor_name(self) -> str:
        return self.source_table.replace(".", "_") + "_cursor"


@dataclass
class TableStats:
    rows_seen: int = 0
    rows_written: int = 0
    vectors_written: int = 0
    zero_norm_vectors: int = 0
    non_finite_vectors: int = 0
    too_short_vectors: int = 0

    def merge(self, other: "TableStats") -> None:
        self.rows_seen += other.rows_seen
        self.rows_written += other.rows_written
        self.vectors_written += other.vectors_written
        self.zero_norm_vectors += other.zero_norm_vectors
        self.non_finite_vectors += other.non_finite_vectors
        self.too_short_vectors += other.too_short_vectors


@dataclass(frozen=True)
class SnapshotPaths:
    input_path: Path
    output_path: Path


class SnapshotWriter:
    """Chunked snapshot writer that keeps bounded memory usage."""

    def __init__(
        self,
        path: Path,
        config: TableConfig,
        chunk_size: int,
        target_dim: int | None,
    ) -> None:
        if chunk_size <= 0:
            raise ValueError("snapshot chunk size must be > 0")
        self.path = path
        self.config = config
        self.chunk_size = chunk_size
        self.target_dim = target_dim
        self._file = None
        self._current_ids: List[int] = []
        self._buffers: Dict[str, List[Sequence[float] | None]] = {
            column: [] for column in config.vector_columns
        }
        self._has_written = False

        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("wb")
        header = {
            "version": SNAPSHOT_VERSION,
            "vector_columns": list(config.vector_columns),
        }
        if target_dim is not None:
            header["target_dim"] = target_dim
        pickle.dump(header, self._file, protocol=pickle.HIGHEST_PROTOCOL)

    def add(self, row_id: int, row_vectors: Sequence[Sequence[float] | None]) -> None:
        if self._file is None:
            return
        self._current_ids.append(int(row_id))
        for column, values in zip(self.config.vector_columns, row_vectors):
            if values is None:
                self._buffers[column].append(None)
            else:
                self._buffers[column].append([float(v) for v in values])
        if len(self._current_ids) >= self.chunk_size:
            self._flush()

    def close(self) -> None:
        if self._file is None:
            return
        self._flush()
        self._file.close()
        self._file = None

    @property
    def has_written(self) -> bool:
        return self._has_written

    def _flush(self) -> None:
        if self._file is None or not self._current_ids:
            return
        chunk = {
            "ids": list(self._current_ids),
            "vectors": {column: list(values) for column, values in self._buffers.items()},
        }
        pickle.dump(chunk, self._file, protocol=pickle.HIGHEST_PROTOCOL)
        self._has_written = True
        self._current_ids.clear()
        for column in self.config.vector_columns:
            self._buffers[column] = []


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Number of rows fetched per batch (default: {DEFAULT_BATCH_SIZE}).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional maximum number of rows to process per table (useful for smoke tests).",
    )
    parser.add_argument(
        "--tolerance",
        type=float,
        default=DEFAULT_TOLERANCE,
        help="Tolerance used when checking for zero-norm and unit vectors (default: 1e-6).",
    )
    parser.add_argument(
        "--target-dim",
        type=int,
        default=DEFAULT_TARGET_DIM,
        help=f"Dimensionality to truncate embeddings to (default: {DEFAULT_TARGET_DIM}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute the truncated vectors but do not write changes back to the database.",
    )
    parser.add_argument(
        "--tables",
        choices=("abstract", "body", "both"),
        default="both",
        help="Select which table(s) to process (default: both).",
    )
    parser.add_argument(
        "--snapshot-dir",
        type=Path,
        default=DEFAULT_SNAPSHOT_DIR,
        help=(
            "Directory where input (768-D) and output (truncated) snapshots are stored. "
            "Defaults to './snapshots'."
        ),
    )
    parser.add_argument(
        "--load-input-snapshots",
        action="store_true",
        help="Deprecated alias for --input-mode snapshot.",
    )
    parser.add_argument(
        "--input-mode",
        choices=("auto", "binary", "dump", "snapshot", "database"),
        default=DEFAULT_INPUT_MODE,
        help=(
            "Select the source for 768-D embeddings: 'auto' (detect binary or CSV dumps, then fallback to snapshot/database), "
            "'binary' (read PostgreSQL COPY binary dumps), 'dump' (CSV/CSV.GZ exports), "
            "'snapshot' (replay cached rows), or 'database' (stream live from PostgreSQL)."
        ),
    )
    parser.add_argument(
        "--snapshot-chunk-size",
        type=int,
        default=DEFAULT_SNAPSHOT_CHUNK_SIZE,
        help=(
            "Number of rows persisted per snapshot chunk (default: "
            f"{DEFAULT_SNAPSHOT_CHUNK_SIZE}). Larger values reduce flushes "
            "but require more memory per chunk."
        ),
    )
    parser.add_argument(
        "--progress-interval",
        type=int,
        default=DEFAULT_PROGRESS_INTERVAL,
        help=(
            "How often (in rows) to print progress updates per table. Set to 0 to disable. "
            f"Default: {DEFAULT_PROGRESS_INTERVAL}."
        ),
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help="Number of parallel workers used for normalization (default based on available CPUs).",
    )
    return parser.parse_args(argv)


def get_connection() -> psycopg.Connection:
    host = os.getenv("POSTGRES_HOST")
    port = os.getenv("POSTGRES_PORT", "5432")
    user = os.getenv("POSTGRES_USER")
    password = os.getenv("POSTGRES_PASSWORD")
    database = os.getenv("POSTGRES_DB")

    missing = [
        name
        for name, value in (
            ("POSTGRES_HOST", host),
            ("POSTGRES_USER", user),
            ("POSTGRES_PASSWORD", password),
            ("POSTGRES_DB", database),
        )
        if not value
    ]
    if missing:
        raise EnvironmentError(f"Missing required environment variables: {', '.join(missing)}")

    conn = psycopg.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        dbname=database,
        autocommit=False,
    )
    register_vector(conn)
    return conn


def get_table_row_count(conn: psycopg.Connection, table: str) -> int | None:
    schema, _, name = table.partition(".")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT reltuples::bigint FROM pg_class WHERE relnamespace = "
                "(SELECT oid FROM pg_namespace WHERE nspname = %s) AND relname = %s",
                (schema or "public", name or table),
            )
            estimate = cur.fetchone()
        if estimate and estimate[0] is not None:
            return int(estimate[0])
    except Exception:
        return None
    return None


def truncate_and_normalize(
    floats: Sequence[float],
    target_dim: int,
    tolerance: float,
) -> tuple[Sequence[float] | None, str]:
    if any(not math.isfinite(v) for v in floats):
        return None, "non_finite"

    if len(floats) < target_dim:
        return None, "too_short"

    truncated = np.asarray(floats[:target_dim], dtype=np.float32)
    norm = float(np.linalg.norm(truncated))

    if not math.isfinite(norm):
        return None, "non_finite"

    if math.isclose(norm, 0.0, abs_tol=tolerance):
        return None, "zero_norm"

    normalized = (truncated / norm).astype(np.float32)
    return normalized.tolist(), "ok"


def normalize_row(
    row_id: int,
    raw_vectors: Sequence[Sequence[float] | None],
    columns: Sequence[str],
    target_dim: int,
    tolerance: float,
) -> tuple[int, Dict[str, Sequence[float]], Dict[str, str]]:
    updates: Dict[str, Sequence[float]] = {}
    issues: Dict[str, str] = {}

    for column, values in zip(columns, raw_vectors):
        if values is None:
            continue

        normalized, reason = truncate_and_normalize(values, target_dim, tolerance)
        if normalized is None:
            issues[column] = reason
            continue

        updates[column] = normalized

    return row_id, updates, issues


def build_select_sql(config: TableConfig, table_name: str | None = None) -> str:
    table = table_name or config.source_table
    select_vectors = ", ".join(f"{col}::vector AS {col}" for col in config.vector_columns)
    return (
        f"SELECT {config.id_column}, {select_vectors} "
        f"FROM {table} ORDER BY {config.id_column}"
    )


def snapshot_paths(snapshot_dir: Path, config: TableConfig) -> SnapshotPaths:
    base = config.source_table.replace(".", "_")
    input_path = snapshot_dir / f"{base}_input.pkl"
    output_path = snapshot_dir / f"{base}_output.pkl"
    return SnapshotPaths(input_path=input_path, output_path=output_path)


def find_latest_binary_dump(snapshot_dir: Path, config: TableConfig) -> tuple[Path | None, list[Path]]:
    schema_prefix = config.source_table.replace(".", "_")
    table_only = config.source_table.split(".")[-1]

    search_patterns = {
        f"{schema_prefix}*.bin",
        f"{table_only}*.bin",
    }

    candidates: list[Path] = []
    for pattern in search_patterns:
        candidates.extend(snapshot_dir.glob(pattern))

    if candidates:
        # Deduplicate paths that may appear in both pattern searches
        candidates = sorted({path.resolve(): path for path in candidates}.values(), key=lambda p: p.stat().st_mtime, reverse=True)
        return candidates[0], candidates

    fallback_names = [
        snapshot_dir / f"{schema_prefix}.bin",
        snapshot_dir / f"{table_only}.bin",
    ]
    return None, fallback_names


def find_csv_dump(snapshot_dir: Path, config: TableConfig) -> tuple[Path | None, list[Path]]:
    base = config.source_table.replace(".", "_")
    candidates = [
        snapshot_dir / f"{base}_dump.csv.gz",
        snapshot_dir / f"{base}_dump.csv",
    ]
    for path in candidates:
        if path.exists():
            return path, candidates
    return None, candidates


def open_text_file(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", newline="")
    return path.open("r", newline="")


def iter_db_rows(
    conn: psycopg.Connection,
    config: TableConfig,
    batch_size: int,
    table_name: str | None = None,
) -> Iterator[Tuple[int, Tuple[Sequence[float] | None, ...]]]:
    select_sql = build_select_sql(config, table_name)
    with conn.cursor(name=config.cursor_name) as cur:
        cur.itersize = batch_size
        cur.execute(select_sql)
        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            for row in rows:
                row_id = row[0]
                vectors = tuple(row[1:])
                yield row_id, vectors


def iter_snapshot_rows(path: Path, config: TableConfig) -> Iterator[Tuple[int, Tuple[Sequence[float] | None, ...]]]:
    with path.open("rb") as fh:
        header = pickle.load(fh)
        if header.get("version") != SNAPSHOT_VERSION:
            raise ValueError(
                f"Unsupported snapshot version in {path}: {header.get('version')}"
            )
        columns = header.get("vector_columns")
        if list(columns) != list(config.vector_columns):
            raise ValueError(
                f"Snapshot columns {columns} do not match expected {config.vector_columns} for {config.source_table}"
            )
        while True:
            try:
                chunk = pickle.load(fh)
            except EOFError:
                break
            ids: Sequence[int] = chunk.get("ids", [])
            vectors_map: Dict[str, Sequence[Sequence[float] | None]] = chunk.get("vectors", {})
            for idx, row_id in enumerate(ids):
                row_vectors = tuple(vectors_map[column][idx] for column in config.vector_columns)
                yield row_id, row_vectors


def iter_dump_rows(path: Path, config: TableConfig) -> Iterator[Tuple[int, Tuple[Sequence[float] | None, ...]]]:
    with open_text_file(path) as fh:
        reader = csv.DictReader(fh)
        if config.id_column not in reader.fieldnames:
            raise ValueError(
                f"Dump file {path} missing required id column '{config.id_column}'. Found {reader.fieldnames}."
            )
        missing_vectors = [c for c in config.vector_columns if c not in reader.fieldnames]
        if missing_vectors:
            raise ValueError(
                f"Dump file {path} missing vector columns: {', '.join(missing_vectors)}"
            )

        for row in reader:
            row_id = int(row[config.id_column])
            vectors: List[Sequence[float] | None] = []
            for column in config.vector_columns:
                raw = row.get(column)
                if raw is None or raw.strip() == "":
                    vectors.append(None)
                    continue
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"Could not parse vector column '{column}' in dump {path} for row {row_id}"
                    ) from exc

                if not isinstance(parsed, list):
                    raise ValueError(
                        f"Vector column '{column}' in dump {path} for row {row_id} is not a list"
                    )
                vectors.append([float(v) for v in parsed])

            yield row_id, tuple(vectors)


PG_COPY_SIGNATURE = b"PGCOPY\n\xff\r\n\x00"


def decode_halfvec(data: bytes) -> List[float]:
    if len(data) < 4 or (len(data) - 4) % 2 != 0:
        raise ValueError("halfvec data has unexpected length")

    dimension = (len(data) - 4) // 2

    # The first four bytes encode the dimension in little-endian format with
    # two bytes of padding. Validate when possible but fall back silently to
    # avoid crashing on slight format variations.
    dim_le = struct.unpack("<H", data[:2])[0]
    dim_be = struct.unpack(">H", data[:2])[0]
    if dim_le not in (dimension, 0) and dim_be not in (dimension, 0):
        # Ignore mismatch; continue using the dimension inferred from payload size.
        pass

    body = memoryview(data)[4:]

    # Try big-endian then little-endian float16 decoding; choose the one that
    # yields the expected dimensionality.
    values = np.frombuffer(body, dtype=">f2", count=dimension)
    if values.shape[0] != dimension:
        values = np.frombuffer(body, dtype="<f2", count=dimension)
        if values.shape[0] != dimension:
            raise ValueError("Unable to decode halfvec payload")

    return values.astype(np.float32, copy=False).tolist()


def iter_binary_dump(path: Path, config: TableConfig) -> Iterator[Tuple[int, Tuple[Sequence[float] | None, ...]]]:
    with path.open("rb") as fh:
        signature = fh.read(len(PG_COPY_SIGNATURE))
        if signature != PG_COPY_SIGNATURE:
            raise ValueError(f"File {path} does not appear to be a PostgreSQL binary COPY dump")

        flags = struct.unpack("!I", fh.read(4))[0]
        extension_length = struct.unpack("!I", fh.read(4))[0]
        if extension_length:
            fh.read(extension_length)

        while True:
            field_count_bytes = fh.read(2)
            if not field_count_bytes:
                raise EOFError(f"Unexpected end of file while reading {path}")
            field_count = struct.unpack("!h", field_count_bytes)[0]
            if field_count == -1:
                break

            fields: List[bytes | None] = []
            for _ in range(field_count):
                length = struct.unpack("!i", fh.read(4))[0]
                if length == -1:
                    fields.append(None)
                else:
                    data = fh.read(length)
                    if len(data) != length:
                        raise EOFError(
                            f"Unexpected end of file while reading column data from {path}"
                        )
                    fields.append(data)

            if not fields:
                continue

            row_id_data = fields[0]
            if row_id_data is None or len(row_id_data) != 8:
                raise ValueError("Expected 8-byte bigint for article_id")
            row_id = struct.unpack("!q", row_id_data)[0]

            vectors: List[Sequence[float] | None] = []
            for field_data, column in zip(fields[1:], config.vector_columns):
                if field_data is None:
                    vectors.append(None)
                else:
                    vectors.append(decode_halfvec(field_data))

            yield row_id, tuple(vectors)


def upsert_row(
    conn: psycopg.Connection,
    config: TableConfig,
    row_id: int,
    column_updates: dict[str, Sequence[float] | None],
) -> None:
    columns = [config.id_column, *config.vector_columns]
    placeholders: List[str] = ["%s"]
    params: List[object] = [row_id]

    for column in config.vector_columns:
        vector = column_updates.get(column)
        if vector is None:
            placeholders.append("NULL")
        else:
            placeholders.append("%s::vector::halfvec")
            params.append(Vector(vector))

    assignments = [f"{column} = EXCLUDED.{column}" for column in config.vector_columns]
    sql_query = (
        f"INSERT INTO {config.target_table} ({', '.join(columns)}) "
        f"VALUES ({', '.join(placeholders)}) "
    )
    if assignments:
        sql_query += f"ON CONFLICT ({config.id_column}) DO UPDATE SET {', '.join(assignments)}"
    else:
        sql_query += f"ON CONFLICT ({config.id_column}) DO NOTHING"

    with conn.cursor() as cur:
        cur.execute(sql_query, params)


def maybe_print_progress(
    label: str,
    stats: TableStats,
    total_rows: int | None,
    progress_interval: int,
) -> None:
    if progress_interval <= 0 or stats.rows_seen == 0:
        return
    if stats.rows_seen % progress_interval != 0:
        return
    if total_rows and total_rows > 0:
        percent = (stats.rows_seen / total_rows) * 100
        print(
            f"  [{label}] Processed {stats.rows_seen:,}/{total_rows:,} rows "
            f"({percent:.2f}%), wrote {stats.rows_written:,} rows."
        )
    else:
        print(
            f"  [{label}] Processed {stats.rows_seen:,} rows so far, "
            f"wrote {stats.rows_written:,} rows."
        )


def normalize_table(
    conn: psycopg.Connection,
    config: TableConfig,
    batch_size: int,
    limit: int | None,
    tolerance: float,
    target_dim: int,
    dry_run: bool,
    snapshot_dir: Path | None,
    input_mode: str,
    snapshot_chunk_size: int,
    progress_interval: int,
    workers: int,
) -> TableStats:
    stats = TableStats()

    snapshot_info = snapshot_paths(snapshot_dir, config) if snapshot_dir else None
    row_iter: Iterator[Tuple[int, Tuple[Sequence[float] | None, ...]]]
    total_rows: int | None = None
    search_dir = snapshot_dir or DEFAULT_SNAPSHOT_DIR
    resolved_mode = input_mode

    if resolved_mode == "auto":
        binary_file, _ = find_latest_binary_dump(search_dir, config)
        if binary_file:
            resolved_mode = "binary"
        else:
            csv_file, _ = find_csv_dump(search_dir, config)
            if csv_file:
                resolved_mode = "dump"
            elif snapshot_info and snapshot_info.input_path.exists():
                resolved_mode = "snapshot"
            else:
                resolved_mode = "database"

    if resolved_mode == "binary":
        dump_file, candidates = find_latest_binary_dump(search_dir, config)
        if dump_file is None:
            raise FileNotFoundError(
                f"No binary dump found for {config.source_table}. Expected files like: "
                + ", ".join(str(p) for p in candidates)
            )
        print(f"  Mode: reading binary dump {dump_file}")
        row_iter = iter_binary_dump(dump_file, config)
        print("  Streaming rows directly from binary dump; expect local disk I/O only.")
    elif resolved_mode == "dump":
        dump_file, candidates = find_csv_dump(search_dir, config)
        if dump_file is None:
            raise FileNotFoundError(
                f"No dump file found for {config.source_table}. Expected one of: "
                + ", ".join(str(p) for p in candidates)
            )
        print(f"  Mode: reading dump file {dump_file}")
        row_iter = iter_dump_rows(dump_file, config)
        print("  Parsing CSV rows from disk; expect local I/O usage.")
    elif resolved_mode == "snapshot":
        if not snapshot_info:
            raise ValueError("Snapshot mode requires --snapshot-dir to be set.")
        if not snapshot_info.input_path.exists():
            raise FileNotFoundError(
                f"Snapshot file {snapshot_info.input_path} not found. Run in database mode first to create it."
            )
        print(f"  Mode: replay cached embeddings from {snapshot_info.input_path}")
        row_iter = iter_snapshot_rows(snapshot_info.input_path, config)
        print(
            f"  Snapshot replay settings: progress_interval={progress_interval}, "
            f"snapshot_chunk_size={snapshot_chunk_size}."
        )
        print("  Reading vectors from local snapshot files; expect disk I/O during load.")
    elif resolved_mode == "database":
        total_rows = get_table_row_count(conn, config.source_table)
        row_iter = iter_db_rows(conn, config, batch_size)
        print("  Mode: streaming from database.")
        if total_rows:
            print(f"  Estimated {total_rows:,} rows in {config.source_table}.")
        else:
            print("  Row count estimate unavailable.")
        print(
            f"  Batch size={batch_size}, snapshot_chunk_size={snapshot_chunk_size}, "
            f"progress_interval={progress_interval}."
        )
        print("  Opening a server-side cursor; expect network/DB activity until first batch arrives.")
    else:
        raise ValueError(f"Unknown input mode: {resolved_mode}")

    workers = max(1, workers)
    executor: ProcessPoolExecutor | None = (
        ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"))
        if workers > 1
        else None
    )

    input_writer: SnapshotWriter | None = None
    output_writer: SnapshotWriter | None = None

    if snapshot_info and resolved_mode == "database":
        input_writer = SnapshotWriter(
            snapshot_info.input_path,
            config,
            chunk_size=snapshot_chunk_size,
            target_dim=None,
        )

    if snapshot_info:
        output_writer = SnapshotWriter(
            snapshot_info.output_path,
            config,
            chunk_size=snapshot_chunk_size,
            target_dim=target_dim,
        )
        print(f"  Output snapshots -> {snapshot_info.output_path}")
        if input_writer is not None:
            print(f"  Input snapshots -> {snapshot_info.input_path}")

    pending_batch: List[Tuple[int, List[Sequence[float] | None], List[Sequence[float] | None]]] = []
    batch_limit = max(batch_size, batch_size * workers)

    def process_batch(batch: List[Tuple[int, List[Sequence[float] | None], List[Sequence[float] | None]]]) -> None:
        if not batch:
            return

        ids = [row_id for row_id, _, _ in batch]
        raw_payloads = [raw for _, _, raw in batch]

        if executor is not None:
            results = list(
                executor.map(
                    normalize_row,
                    ids,
                    raw_payloads,
                    repeat(config.vector_columns),
                    repeat(target_dim),
                    repeat(tolerance),
                )
            )
        else:
            results = [
                normalize_row(row_id, raw, config.vector_columns, target_dim, tolerance)
                for row_id, raw in zip(ids, raw_payloads)
            ]

        for (row_id, formatted_row, _), (res_row_id, updates, issues) in zip(batch, results):
            if row_id != res_row_id:
                raise ValueError("Row identifier mismatch during normalization batch processing")

            normalized_row: List[Sequence[float] | None] = []
            for column in config.vector_columns:
                reason = issues.get(column)
                if reason == "zero_norm":
                    stats.zero_norm_vectors += 1
                elif reason == "non_finite":
                    stats.non_finite_vectors += 1
                elif reason == "too_short":
                    stats.too_short_vectors += 1

                normalized_vec = updates.get(column)
                normalized_row.append(normalized_vec)

            if input_writer is not None:
                input_writer.add(row_id, formatted_row)
            if output_writer is not None:
                output_writer.add(row_id, normalized_row)

            if updates:
                if dry_run:
                    stats.rows_written += 1
                    stats.vectors_written += len(updates)
                else:
                    upsert_row(conn, config, row_id, updates)
                    stats.rows_written += 1
                    stats.vectors_written += len(updates)

            maybe_print_progress(config.source_table, stats, total_rows, progress_interval)

    try:
        for row_id, raw_vectors in row_iter:
            stats.rows_seen += 1

            if stats.rows_seen == 1:
                if resolved_mode == "snapshot":
                    print("  Received first row from snapshot; normalization in progress.")
                elif resolved_mode == "dump":
                    print("  Received first row from dump file; normalization in progress.")
                elif resolved_mode == "binary":
                    print("  Received first row from binary dump; normalization in progress.")
                else:
                    print("  Received first row from database; normalization in progress.")
                if progress_interval > 0:
                    print(
                        "  Subsequent progress updates appear every "
                        f"{progress_interval:,} rows."
                    )

            formatted_row: List[Sequence[float] | None] = []
            raw_for_norm: List[Sequence[float] | None] = []

            for raw_value in raw_vectors:
                if raw_value is None:
                    formatted_row.append(None)
                    raw_for_norm.append(None)
                else:
                    if isinstance(raw_value, np.ndarray):
                        values = raw_value.astype(np.float32).tolist()
                    else:
                        values = [float(v) for v in raw_value]
                    formatted_row.append(values)
                    raw_for_norm.append(values)

            pending_batch.append((row_id, formatted_row, raw_for_norm))

            if len(pending_batch) >= batch_limit:
                process_batch(pending_batch)
                pending_batch.clear()

            if limit is not None and stats.rows_seen >= limit:
                break

        if pending_batch:
            process_batch(pending_batch)
            pending_batch.clear()
    except Exception:
        conn.rollback()
        raise
    else:
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    finally:
        if executor is not None:
            executor.shutdown()
        if input_writer is not None:
            input_writer.close()
            if input_writer.has_written:
                print(f"  Wrote input snapshot to {input_writer.path}")
        if output_writer is not None:
            output_writer.close()
            if output_writer.has_written:
                print(f"  Wrote output snapshot to {output_writer.path}")
    if total_rows and stats.rows_seen < total_rows:
        print(
            f"  [{config.source_table}] Reached user-specified limit ({stats.rows_seen:,} rows)."
        )

    return stats


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)

    if args.load_input_snapshots and args.input_mode == DEFAULT_INPUT_MODE:
        print("--load-input-snapshots is deprecated; using snapshot input mode.")
        args.input_mode = "snapshot"

    conn = get_connection()

    print(
        "Run settings: batch_size={batch}, target_dim={dim}, dry_run={dry}, "
        "progress_interval={progress}, snapshot_dir={snap}, chunk_size={chunk}, limit={limit}, "
        "input_mode={mode}, workers={workers}".format(
            batch=args.batch_size,
            dim=args.target_dim,
            dry=args.dry_run,
            progress=args.progress_interval,
            snap=args.snapshot_dir,
            chunk=args.snapshot_chunk_size,
            limit=args.limit or "<none>",
            mode=args.input_mode,
            workers=args.workers,
        )
    )

    configs: list[TableConfig] = []
    if args.tables in {"abstract", "both"}:
        configs.append(
            TableConfig(
                source_table="pubmed.ts_pubmed_embed_abstract",
                target_table="pubmed.ts_pubmed_embed_abstract_srv",
                id_column="article_id",
                vector_columns=("vector",),
            )
        )
    if args.tables in {"body", "both"}:
        configs.append(
            TableConfig(
                source_table="pubmed.ts_pubmed_embed_body_sections",
                target_table="pubmed.ts_pubmed_embed_body_sections_srv",
                id_column="article_id",
                vector_columns=(
                    "conclusion_vector",
                    "discussion_vector",
                    "introduction_vector",
                    "methods_vector",
                    "results_vector",
                ),
            )
        )

    if args.snapshot_dir:
        args.snapshot_dir.mkdir(parents=True, exist_ok=True)

    overall = TableStats()
    try:
        for config in configs:
            print(f"Normalizing {config.source_table} -> {config.target_table} ...")
            stats = normalize_table(
                conn=conn,
                config=config,
                batch_size=args.batch_size,
                limit=args.limit,
                tolerance=args.tolerance,
                target_dim=args.target_dim,
                dry_run=args.dry_run,
                snapshot_dir=args.snapshot_dir,
                input_mode=args.input_mode,
                snapshot_chunk_size=args.snapshot_chunk_size,
                progress_interval=args.progress_interval,
                workers=args.workers,
            )
            overall.merge(stats)
            print(
                f"  Processed {stats.rows_seen} rows, wrote {stats.rows_written} rows, "
                f"normalized {stats.vectors_written} vectors."
            )
            if stats.zero_norm_vectors:
                print(f"  Skipped {stats.zero_norm_vectors} zero-norm vectors.")
            if stats.non_finite_vectors:
                print(f"  Skipped {stats.non_finite_vectors} vectors containing NaN/Inf values.")
            if stats.too_short_vectors:
                print(
                    f"  Skipped {stats.too_short_vectors} vectors shorter than {args.target_dim} dimensions."
                )
    finally:
        conn.close()

    print("Done.")
    print(
        f"Total rows processed: {overall.rows_seen}, rows written: {overall.rows_written}, "
        f"vectors normalized: {overall.vectors_written}."
    )
    if overall.zero_norm_vectors:
        print(f"Total zero-norm vectors skipped: {overall.zero_norm_vectors}.")
    if overall.non_finite_vectors:
        print(f"Total non-finite vectors skipped: {overall.non_finite_vectors}.")
    if overall.too_short_vectors:
        print(f"Total short vectors skipped: {overall.too_short_vectors}.")

    if args.dry_run:
        print("No changes were written (dry-run mode).")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
