from lib.documents import extraction as _extraction

for _name in dir(_extraction):
    if not _name.startswith('_'):
        globals()[_name] = getattr(_extraction, _name)

__all__ = [name for name in globals() if not name.startswith('_')]
