#!/usr/bin/env python3
r"""
Generate a CSV to populate ts_arxiv.orgs_ror and ts_arxiv.orgs_nk from matches.tsv.

Input TSV columns (header required):
  doc	entity_ids	entity_names	match_count

Example row:
  /path/.../00001ba1432df0ba27c42a94df13416f.md	ROR:053fq8t95	Swansea University	2

Rules:
  - Extract the hash from the doc filename (basename without .md).
  - Split entity_ids on '|' and collect into ROR and NK sets based on prefix.
  - Normalize IDs by REMOVING the 'ror:' and 'nk:' prefixes.
  - Output one row per hash with JSON arrays for orgs_ror and orgs_nk (bare IDs).
  - Skip hashes that have no associated IDs.

Output CSV header:
  hash,orgs_ror,orgs_nk

Usage:
  python scripts/export_paper_orgs_csv.py --input /path/to/matches.tsv --output ts_arxiv_orgs_assignments.csv

Loading strategy (psql):
  CREATE TEMP TABLE stage_paper_orgs (
    hash      text PRIMARY KEY,
    orgs_ror  jsonb,
    orgs_nk   jsonb
  );
  \copy stage_paper_orgs (hash, orgs_ror, orgs_nk) FROM 'ts_arxiv_orgs_assignments.csv' CSV HEADER;
  UPDATE public.ts_arxiv a
  SET orgs_ror = s.orgs_ror,
      orgs_nk  = s.orgs_nk
  FROM stage_paper_orgs s
  WHERE a.hash = s.hash;
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from typing import Any, Dict, Iterable, Optional


def parse_matches(input_path: str) -> Dict[str, Dict[str, set[str]]]:
    """Return mapping: hash -> { 'ror': set[str], 'nk': set[str] }"""
    result: Dict[str, Dict[str, set[str]]] = {}
    with open(input_path, "r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        # Normalize fieldnames just in case
        field_map = {k.strip().lower(): k for k in (reader.fieldnames or [])}
        get = lambda key: field_map.get(key)
        doc_key = get("doc") or "doc"
        ids_key = get("entity_ids") or "entity_ids"

        for row in reader:
            doc = (row.get(doc_key) or "").strip()
            if not doc:
                continue
            base = os.path.basename(doc)
            hash_part = base.split(".", 1)[0]
            if not hash_part:
                continue

            ids_raw = (row.get(ids_key) or "").strip()
            if not ids_raw:
                # no entity ids
                continue

            for token in ids_raw.split("|"):
                token = token.strip()
                if not token:
                    continue
                t_low = token.lower()
                if t_low.startswith("ror:"):
                    kind = "ror"
                    value = token.split(":", 1)[1]
                elif t_low.startswith("nk:"):
                    kind = "nk"
                    value = token.split(":", 1)[1]
                else:
                    # Unknown kind; skip
                    continue

                bucket = result.setdefault(hash_part, {"ror": set(), "nk": set()})
                bucket[kind].add(value)

    return result


def export(assignments: Dict[str, Dict[str, set[str]]], out_path: Optional[str]) -> None:
    out_fh = sys.stdout if out_path in (None, "-") else open(out_path, "w", encoding="utf-8", newline="")
    try:
        writer = csv.writer(out_fh)
        writer.writerow(["hash", "orgs_ror", "orgs_nk"])
        for h, kinds in assignments.items():
            ror_vals = sorted(kinds.get("ror", set()))
            nk_vals = sorted(kinds.get("nk", set()))
            # Skip rows that would write empty arrays? We include only if any values
            if not ror_vals and not nk_vals:
                continue
            writer.writerow([
                h,
                json.dumps(ror_vals, ensure_ascii=False),
                json.dumps(nk_vals, ensure_ascii=False),
            ])
    finally:
        if out_fh is not sys.stdout:
            out_fh.close()


def main(argv: Optional[Iterable[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Export ts_arxiv org arrays CSV from matches.tsv")
    ap.add_argument("--input", required=True, help="Path to matches.tsv (with header)")
    ap.add_argument("--output", default="-", help="Output CSV path (default: stdout)")
    args = ap.parse_args(argv)

    assignments = parse_matches(args.input)
    export(assignments, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
