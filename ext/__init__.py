def get_ext(type):
    if type == 'vintage-450k':
        from .vintage450k import client, insert, map_meta
        return client, insert, map_meta
    elif type == 'wikift':
        from .ext_wikift import client, insert, map_meta
        return client, insert, map_meta
    else:
        raise ValueError(f'Invalid EXT type: {type}')


__all__ = [
    'get_ext',
]
