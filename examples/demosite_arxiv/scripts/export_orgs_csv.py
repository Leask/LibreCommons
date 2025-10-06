#!/usr/bin/env python3
r"""
Export a CSV for ts_arxiv_orgs from org_vocab.jsonl.

Input JSONL records contain organization entries like:
  {
    "id": "ror:04eswfz98" | "nk:04675e24f406",
    "canonical_name": "...",
    "ror_id": "04eswfz98" | null,
    "countries": ["Canada", ...],
    "brand_id": "brand:..." | null,
    ... (other fields not used here)
  }

This script outputs a CSV with header:
  rorid,nkid,name,country,brandid

Notes:
- We do not expect introductions or other sensitive content here; this is a simple
  orgs catalog export.
- We never synthesize or render content from papers; this is a standalone mapping
  for institutions only.
- rorid is stored WITHOUT the "ror:" prefix (e.g., "04eswfz98").
- nkid is stored WITHOUT the "nk:" prefix (e.g., "04675e24f406").
- brandid is stored WITHOUT the "brand:" prefix (e.g., "9c2456a663a2").
- country is a single value; we select the first non-empty from `countries`, or if
  absent, the first available `sources[*].country`.

Usage:
  python scripts/export_orgs_csv.py --input /path/to/org_vocab.jsonl --output ts_arxiv_orgs.csv [--fix-mojibake]

You can then load into Postgres, for example:
  \copy public.ts_arxiv_orgs (rorid, nkid, name, country, brandid)
    FROM 'ts_arxiv_orgs.csv' CSV HEADER;
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from typing import Any, Dict, Iterable, Optional, Tuple
import unicodedata


def detect_ids(rec: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """Return (rorid, nkid) where:

    - rorid is normalized WITHOUT the "ror:" prefix.
    - nkid is normalized WITHOUT the "nk:" prefix.
    """
    rid: Optional[str] = rec.get("id")
    ror_id_raw: Optional[str] = rec.get("ror_id")

    rorid: Optional[str] = None
    nkid: Optional[str] = None

    if isinstance(rid, str):
        if rid.startswith("ror:"):
            rorid = rid.split(":", 1)[1]
        elif rid.startswith("nk:"):
            nkid = rid.split(":", 1)[1]

    if rorid is None and isinstance(ror_id_raw, str) and ror_id_raw.strip():
        rorid = ror_id_raw.strip()

    return rorid, nkid


SUSPICIOUS_SEQS = (
    # Core signals of UTF-8 decoded as cp1252/latin-1
    "Ã", "Â", "â", "�",
    # Frequent Central/Eastern European mojibake patterns
    "Ä°", "Ä±", "ÄŒ", "Ä", "Ä›", "Äš", "Å¡", "Å‚", "Å„", "Å›", "Å¼", "Åº", "Å½", "Å¾",
)


def _suspicion_score(s: str) -> int:
    return sum(s.count(tok) for tok in SUSPICIOUS_SEQS)


def looks_mojibake(s: str) -> bool:
    return _suspicion_score(s) > 0


def maybe_repair_text(s: str) -> str:
    """Attempt to repair common cp1252/latin-1 mojibake.

    Strategy: generate candidates via cp1252->utf8 and latin-1->utf8,
    then choose the one with the lowest suspicion score. On ties,
    prefer the one with more non-ASCII letters.
    """
    if not s or not looks_mojibake(s):
        return s

    candidates = [s]
    for codec in ("cp1252", "latin-1"):
        try:
            candidates.append(s.encode(codec, errors="strict").decode("utf-8", errors="strict"))
        except Exception:
            pass

    # Rank candidates
    def rank(val: str) -> tuple[int, int]:
        susp = _suspicion_score(val)
        letters_non_ascii = sum(
            1 for ch in val
            if ord(ch) > 127 and unicodedata.category(ch).startswith("L")
        )
        # Lower suspicion is better; higher diacritic letters is better
        return (susp, -letters_non_ascii)

    best = min(candidates, key=rank)
    return best


def choose_country(rec: Dict[str, Any]) -> Optional[str]:
    """Pick a single country value.

    Strategy: first non-empty value from `countries` list; otherwise first available
    country from `sources[*].country`.
    """
    countries = rec.get("countries")
    if isinstance(countries, list):
        for c in countries:
            if isinstance(c, str) and c.strip():
                return c.strip()

    sources = rec.get("sources")
    if isinstance(sources, list):
        for s in sources:
            if isinstance(s, dict):
                c = s.get("country")
                if isinstance(c, str) and c.strip():
                    return c.strip()

    return None


def iter_jsonl(path: str) -> Iterable[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as f:
        for ln, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as e:
                print(f"Skipping invalid JSON at line {ln}: {e}", file=sys.stderr)
                continue
            if not isinstance(rec, dict):
                print(f"Skipping non-object JSON at line {ln}", file=sys.stderr)
                continue
            yield rec


def export(org_vocab_path: str, out_path: Optional[str] = None, fix_mojibake: bool = False) -> None:
    # CSV header aligned to ts_arxiv_orgs columns (excluding serial PK)
    fieldnames = ["rorid", "nkid", "name", "country", "brandid"]

    out_fh = sys.stdout if out_path in (None, "-") else open(out_path, "w", encoding="utf-8", newline="")
    try:
        writer = csv.DictWriter(out_fh, fieldnames=fieldnames)
        writer.writeheader()

        seen_keys = set()  # dedupe by (rorid, nkid)

        for rec in iter_jsonl(org_vocab_path):
            rorid, nkid = detect_ids(rec)
            name = rec.get("canonical_name")
            brandid = rec.get("brand_id")
            country = choose_country(rec)

            # Normalize values
            if isinstance(name, str):
                if fix_mojibake:
                    name = maybe_repair_text(name)
                name = unicodedata.normalize("NFC", name.strip())
            else:
                name = None
            if isinstance(brandid, str):
                brandid = brandid.strip()
                if brandid.startswith("brand:"):
                    brandid = brandid.split(":", 1)[1]
            else:
                brandid = None

            # Skip if we lack a name; table requires name NOT NULL
            if not name:
                continue

            key = (rorid or "", nkid or "")
            if key in seen_keys:
                continue
            seen_keys.add(key)

            writer.writerow({
                "rorid": rorid or None,
                "nkid": nkid or None,
                "name": name,
                "country": country or None,
                "brandid": brandid or None,
            })
    finally:
        if out_fh is not sys.stdout:
            out_fh.close()


def main(argv: Optional[Iterable[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Export ts_arxiv_orgs CSV from org_vocab.jsonl")
    ap.add_argument("--input", required=True, help="Path to org_vocab.jsonl")
    ap.add_argument("--output", default="-", help="Output CSV path (default: stdout)")
    ap.add_argument("--fix-mojibake", action="store_true", help="Attempt to repair common cp1252/latin-1 mojibake in names")
    args = ap.parse_args(argv)

    export(args.input, args.output, fix_mojibake=args.fix_mojibake)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
