#!/usr/bin/env python3
"""Load normalized embeddings from a snapshot pickle into the *_srv tables."""

from __future__ import annotations

import argparse
import pickle
import sys
from pathlib import Path
from typing import Dict, Iterator, Sequence

import normalize_pubmed_vectors as normalizer


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="Path to output snapshot pickle (e.g. pubmed_ts_*.pkl)")
    parser.add_argument(
        "--table",
        required=True,
        help="Fully-qualified destination table name (e.g. pubmed.ts_pubmed_embed_abstract_srv)",
    )
    parser.add_argument(
        "--id-column",
        default="article_id",
        help="Primary key column (default: article_id)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=1000,
        help="Number of rows to write before committing (default: 1000)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional cap on number of rows to import (useful for smoke tests)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse snapshot without writing to the database.",
    )
    return parser.parse_args()


def iter_snapshot_rows(path: Path) -> Iterator[tuple[int, Dict[str, Sequence[float] | None]]]:
    with path.open("rb") as fh:
        header = pickle.load(fh)
        columns = list(header.get("vector_columns", []))
        if not columns:
            raise ValueError(f"Snapshot {path} missing vector_columns metadata.")

        while True:
            try:
                chunk = pickle.load(fh)
            except EOFError:
                break

            ids: Sequence[int] = chunk.get("ids", [])
            vectors_map: Dict[str, Sequence[Sequence[float] | None]] = chunk.get("vectors", {})
            if not ids:
                continue

            for idx, article_id in enumerate(ids):
                row_vectors = {
                    column: vectors_map[column][idx]
                    if column in vectors_map and vectors_map[column][idx] is not None
                    else None
                    for column in columns
                }
                yield article_id, row_vectors


def apply_snapshot(
    snapshot_path: Path,
    table: str,
    id_column: str,
    batch_size: int,
    limit: int | None,
    dry_run: bool,
) -> int:
    print(f"Loading snapshot {snapshot_path} -> {table}")

    row_iterator = iter_snapshot_rows(snapshot_path)
    try:
        first_article_id, first_row = next(row_iterator)
    except StopIteration:
        print("Snapshot appears to be empty. Nothing to do.")
        return 0

    vector_columns = list(first_row.keys())
    print(f"Detected vector columns: {vector_columns}")

    # Rewind iterator including first row
    def rows():
        yield first_article_id, first_row
        yield from row_iterator

    config = normalizer.TableConfig(
        source_table=table,
        target_table=table,
        id_column=id_column,
        vector_columns=tuple(vector_columns),
    )

    conn = normalizer.get_connection()
    total_written = 0
    total_rows = 0

    try:
        with conn:
            batch_counter = 0
            for article_id, row_vectors in rows():
                total_rows += 1
                if limit is not None and total_rows > limit:
                    break

                if not dry_run:
                    updates = {
                        column: list(row_vectors[column])
                        for column in vector_columns
                        if row_vectors[column] is not None
                    }
                    if updates:
                        normalizer.upsert_row(conn, config, article_id, updates)
                        total_written += 1

                batch_counter += 1
                if batch_counter >= batch_size:
                    if not dry_run:
                        conn.commit()
                    print(f"  Processed {total_rows:,} rows...")
                    batch_counter = 0

            if not dry_run:
                conn.commit()
    finally:
        conn.close()

    print(
        f"Done. Rows inspected: {total_rows:,}. "
        + ("No changes written (dry-run)." if dry_run else f"Rows updated: {total_written:,}.")
    )
    return total_written


def main() -> int:
    args = parse_args()
    apply_snapshot(
        snapshot_path=args.snapshot,
        table=args.table,
        id_column=args.id_column,
        batch_size=args.batch_size,
        limit=args.limit,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
