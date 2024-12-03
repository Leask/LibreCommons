def get_ext(type):
    if type == 'vintage-450k':
        from . import vintage450k
        return vintage450k
    elif type == 'wikift':
        from . import wikift
        return wikift
    elif type == 'VTSNLP':
        from . import vtsnlp
        return vtsnlp
    else:
        raise ValueError(f'Invalid EXT type: {type}')


__all__ = [
    'get_ext',
]
