def get_ext(type):
    if type == 'vintage-450k':
        from . import vintage450k
        return vintage450k
    elif type == 'wikift':
        from . import ext_wikift
        return ext_wikift
    else:
        raise ValueError(f'Invalid EXT type: {type}')


__all__ = [
    'get_ext',
]
