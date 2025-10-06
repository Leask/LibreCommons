#!/usr/bin/env python3
"""Verify normalization by comparing binary dumps with normalized snapshot output."""

from __future__ import annotations

import argparse
import pickle
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Sequence, Tuple

import numpy as np

PG_COPY_SIGNATURE = b"PGCOPY\n\xff\r\n\x00"


@dataclass(frozen=True)
class SnapshotRow:
    article_id: int
    vectors: Dict[str, np.ndarray]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path, help="Path to PostgreSQL COPY binary dump (.bin).")
    parser.add_argument("--snapshot", required=True, type=Path, help="Path to normalized snapshot pickle file.")
    parser.add_argument("--count", type=int, default=5, help="Number of rows to inspect (default: 5).")
    parser.add_argument(
        "--target-dim",
        type=int,
        default=256,
        help="Expected dimensionality of normalized vectors (default: 256).",
    )
    return parser.parse_args()


def decode_halfvec(data: bytes, *, row_index: int | None = None, column: str | None = None) -> np.ndarray:
    if len(data) < 4 or (len(data) - 4) % 2 != 0:
        context = f" (row={row_index}, column={column}, len={len(data)})" if row_index is not None else ""
        raise ValueError(f"halfvec data has unexpected length{context}")

    dimension = (len(data) - 4) // 2
    body = memoryview(data)[4:]

    values = np.frombuffer(body, dtype=">f2", count=dimension)
    if values.shape[0] != dimension:
        values = np.frombuffer(body, dtype="<f2", count=dimension)
        if values.shape[0] != dimension:
            context = f" (row={row_index}, column={column}, dimension={dimension})" if row_index is not None else ""
            raise ValueError(f"Unable to decode halfvec payload{context}")

    return values.astype(np.float32, copy=False)


def iter_binary_rows(path: Path, columns: Sequence[str]) -> Iterator[Tuple[int, List[np.ndarray]]]:
    with path.open("rb") as fh:
        signature = fh.read(len(PG_COPY_SIGNATURE))
        if signature != PG_COPY_SIGNATURE:
            raise ValueError(f"{path} is not a PostgreSQL COPY binary dump")

        fh.read(4)  # flags (ignored)
        extension_length = struct.unpack("!I", fh.read(4))[0]
        if extension_length:
            fh.read(extension_length)

        row_index = 0
        while True:
            field_count_bytes = fh.read(2)
            if not field_count_bytes:
                raise EOFError("Unexpected EOF while reading row field count")
            field_count = struct.unpack("!h", field_count_bytes)[0]
            if field_count == -1:
                break

            fields: List[bytes | None] = []
            for _ in range(field_count):
                length = struct.unpack("!i", fh.read(4))[0]
                if length == -1:
                    fields.append(None)
                else:
                    chunk = fh.read(length)
                    if len(chunk) != length:
                        raise EOFError("Unexpected EOF while reading field data")
                    fields.append(chunk)

            row_id_data = fields[0]
            if row_id_data is None or len(row_id_data) != 8:
                raise ValueError("Expected bigint article_id in first column")
            article_id = struct.unpack("!q", row_id_data)[0]

            vectors: List[np.ndarray] = []
            if len(fields) - 1 < len(columns):
                raise ValueError(
                    f"Row {row_index} has fewer vector columns ({len(fields) - 1}) than expected ({len(columns)})."
                )

            for idx, column_name in enumerate(columns):
                field = fields[idx + 1]
                if field is None:
                    vectors.append(np.array([], dtype=np.float32))
                else:
                    vectors.append(
                        decode_halfvec(field, row_index=row_index, column=column_name)
                    )

            yield article_id, vectors
            row_index += 1


def iter_snapshot_rows(path: Path) -> Iterator[SnapshotRow]:
    with path.open("rb") as fh:
        header = pickle.load(fh)
        columns = list(header.get("vector_columns", []))
        if not columns:
            raise ValueError("Snapshot missing vector_columns metadata")

        while True:
            try:
                chunk = pickle.load(fh)
            except EOFError:
                break
            ids: Sequence[int] = chunk.get("ids", [])
            vectors_map: Dict[str, Sequence[Sequence[float] | None]] = chunk.get("vectors", {})
            for idx, article_id in enumerate(ids):
                row_vectors = {
                    column: np.asarray(vectors_map[column][idx], dtype=np.float32)
                    if vectors_map[column][idx] is not None
                    else None
                    for column in columns
                }
                yield SnapshotRow(article_id=article_id, vectors=row_vectors)


def print_row_diagnostics(
    row_index: int,
    article_id: int,
    columns: Sequence[str],
    original_vectors: List[np.ndarray],
    normalized_vectors: Dict[str, np.ndarray | None],
    target_dim: int,
) -> None:
    print(f"Row {row_index} – article_id={article_id}")
    for column, original in zip(columns, original_vectors):
        normalized = normalized_vectors.get(column)
        if original.size == 0:
            print(f"  {column}: original=NULL, normalized={'NULL' if normalized is None else 'present'}")
            continue

        trunc = original[:target_dim]
        orig_norm = float(np.linalg.norm(trunc))
        print(f"  {column}:")
        print(f"    original_dim={original.size}, truncated_norm={orig_norm:.6f}")
        print(f"    original_head={np.round(trunc[:5], 6)}")

        if normalized is None:
            print("    normalized vector missing")
            continue

        norm_len = normalized.shape[0]
        unit_norm = float(np.linalg.norm(normalized))
        diff = np.max(np.abs(normalized - (trunc / orig_norm))) if orig_norm else float("nan")
        print(f"    normalized_dim={norm_len}, normalized_norm={unit_norm:.6f}")
        print(f"    normalized_head={np.round(normalized[:5], 6)}")
        print(f"    max_abs_diff_vs_expected={diff:.6e}")
    print()


def main() -> int:
    args = parse_args()

    snapshot_iter = iter_snapshot_rows(args.snapshot)

    try:
        snapshot_first = next(snapshot_iter)
    except StopIteration:
        raise ValueError(f"Snapshot {args.snapshot} appears to be empty")

    columns = list(snapshot_first.vectors.keys())
    print(f"Columns detected: {columns}")
    print(f"Inspecting first {args.count} rows...\n")

    binary_iter = iter_binary_rows(args.binary, columns)

    snapshot_rows = [snapshot_first, *[next(snapshot_iter, None) for _ in range(args.count - 1)]]
    snapshot_rows = [row for row in snapshot_rows if row is not None]

    for idx, snapshot_row in enumerate(snapshot_rows):
        try:
            article_id, originals = next(binary_iter)
        except StopIteration:
            raise ValueError("Binary dump contains fewer rows than snapshot")

        if article_id != snapshot_row.article_id:
            print(
                f"WARNING: article_id mismatch binary={article_id} vs snapshot={snapshot_row.article_id}. "
                "Skipping detailed comparison for this row."
            )
            continue

        print_row_diagnostics(
            row_index=idx,
            article_id=article_id,
            columns=columns,
            original_vectors=originals,
            normalized_vectors=snapshot_row.vectors,
            target_dim=args.target_dim,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
