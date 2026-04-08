from lib.documents import chunking as _chunking

for _name in dir(_chunking):
    if not _name.startswith('_'):
        globals()[_name] = getattr(_chunking, _name)

__all__ = [name for name in globals() if not name.startswith('_')]
