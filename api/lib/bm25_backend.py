from lib.retrieval import bm25_backend as _bm25_backend

for _name in dir(_bm25_backend):
    if not _name.startswith('_'):
        globals()[_name] = getattr(_bm25_backend, _name)

__all__ = [name for name in globals() if not name.startswith('_')]
