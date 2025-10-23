#!/usr/bin/env python3

import argparse
import json
import os
import sys

import requests


def build_payload(reranker: str | None) -> dict:
    payload = {
        "query": "Explain the benefits of solar energy.",
        "documents": [
            "Solar energy is sustainable and reduces carbon footprint.",
            "Chocolate cake recipes are delicious and varied.",
            "Solar panels can lower electricity bills for homeowners.",
        ]
        # , "top_n": 2,
    }
    if reranker:
        payload["reranker"] = reranker
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Smoke test for the /rerank endpoint.")
    parser.add_argument(
        "--server-url",
        default=os.environ.get("SERVER_URL", "http://localhost:8003"),
        help="Base URL of the model server (default: %(default)s or $SERVER_URL).",
    )
    parser.add_argument(
        "--reranker",
        default=os.environ.get("RERANKER"),
        help="Optional reranker override (can also use $RERANKER).",
    )
    args = parser.parse_args()

    endpoint = args.server_url.rstrip("/") + "/rerank"
    payload = build_payload(args.reranker)

    print(f"> POST {endpoint}")
    try:
        response = requests.post(
            endpoint,
            headers={"Content-Type": "application/json"},
            data=json.dumps(payload),
            timeout=30,
        )
    except requests.RequestException as exc:
        print(f"Request error: {exc}", file=sys.stderr)
        return 1

    print(f"Status: {response.status_code}")
    try:
        parsed = response.json()
        print(json.dumps(parsed, indent=2))
    except ValueError:
        print(response.text)
    return 0 if response.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
