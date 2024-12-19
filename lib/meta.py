from lib.utilitas import read_file
import json
import pandas


# https: // huggingface.co/datasets/SilentAntagonist/vintage-photography-450k-high-quality-captions/tree/main
def parse_parquet(filename):
    return [line.to_dict() for line in pandas.read_parquet(
        filename, engine='pyarrow'
    ).iterrows()]


def parse_jsonl(filename):
    return [json.loads(line) for line in read_file(filename)]


__all__ = [
    'parse_jsonl',
    'parse_parquet',
]
