#!/usr/bin/env python3
"""
Minimal smoke test for:
  • pg8000 + SQLAlchemy query through optional SOCKS5 proxy
  • boto3 PDF download from S3 through same proxy

Env vars required:
  POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER,
  POSTGRES_PASSWORD, POSTGRES_DB
  S3_BUCKET,  S3_ENDPOINT,  AWS_ACCESS_KEY_ID,  AWS_SECRET_ACCESS_KEY
"""

import os, socket, argparse, tempfile
import socks               # PySocks
import pg8000.dbapi
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
import boto3

# ---------- proxy helper ------------------------------------------------- #
def use_proxy(enable: bool):
    """If *enable*, monkey‑patch socket.socket so all new TCP goes via SOCKS5."""
    if enable:
        socks.set_default_proxy(socks.SOCKS5, "127.0.0.1", 1055)
        socket.socket = socks.socksocket
        print("SOCKS5 proxy ENABLED → localhost:1055")
    else:
        print("SOCKS5 proxy disabled")

# ---------- CLI ---------------------------------------------------------- #
p = argparse.ArgumentParser()
g = p.add_mutually_exclusive_group()
g.add_argument("--socks5",    dest="socks5", action="store_true",
               help="force proxy")
g.add_argument("--no-socks5", dest="socks5", action="store_false",
               help="force direct")
p.set_defaults(socks5=None)       # autodetect
args = p.parse_args()

# decide
if args.socks5 is None:
    args.socks5 = bool(os.getenv("TAILSCALE_AUTHKEY"))
use_proxy(args.socks5)

# ---------- SQLAlchemy engine (pg8000) ----------------------------------- #
db_url = URL.create(
    "postgresql+pg8000",
    username=os.environ["POSTGRES_USER"],
    password=os.environ["POSTGRES_PASSWORD"],
    host=os.environ["POSTGRES_HOST"],
    port=int(os.environ["POSTGRES_PORT"]),
    database=os.environ["POSTGRES_DB"],
)

# pg8000 is pure Python → the global socket patch is enough
engine = create_engine(db_url, future=True)

with engine.begin() as conn:
    row = conn.execute(
        text("SELECT id, paper_id, title, hash FROM ts_arxiv LIMIT 1")
    ).first()
    if not row:
        raise RuntimeError("ts_arxiv table is empty!")

print("\nDB row:")
print(dict(row._mapping))

# ---------- S3 download -------------------------------------------------- #
bucket = os.environ["S3_BUCKET"]
key    = f"arxiv/{row.hash}.pdf"
dest   = tempfile.gettempdir() + "/demo_download.pdf"

print(f"\nDownloading s3://{bucket}/{key}  →  {dest}")
s3 = boto3.client(
    "s3",
    endpoint_url=os.environ["S3_ENDPOINT"],
    aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
    aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
)

# boto3 also honours the global socket patch we already installed
s3.download_file(bucket, key, dest)
print("…download complete")

# quick sanity check
size = os.path.getsize(dest)
print(f"Saved {size/1024:.1f} kB to {dest}")
