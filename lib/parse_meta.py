import pandas


# https: // huggingface.co/datasets/SilentAntagonist/vintage-photography-450k-high-quality-captions/tree/main
meta = pandas.read_parquet(
    '/Volumes/Ann/T/vintage-450k.parquet', engine='pyarrow')

__all__ = [
    'meta'
]
