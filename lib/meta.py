import pandas


# https: // huggingface.co/datasets/SilentAntagonist/vintage-photography-450k-high-quality-captions/tree/main
def parse(filename):
    return pandas.read_parquet(filename, engine='pyarrow')


__all__ = [
    'parse'
]
