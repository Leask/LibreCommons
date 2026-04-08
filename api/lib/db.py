from lib.retrieval import db as _db

for _name in dir(_db):
    if not _name.startswith('_'):
        globals()[_name] = getattr(_db, _name)

__all__ = [name for name in globals() if not name.startswith('_')]
