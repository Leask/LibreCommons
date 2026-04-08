from lib.documents import jats as _jats

for _name in dir(_jats):
    if not _name.startswith('_'):
        globals()[_name] = getattr(_jats, _name)

__all__ = [name for name in globals() if not name.startswith('_')]
