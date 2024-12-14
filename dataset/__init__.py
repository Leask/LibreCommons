def get_dataset(name):
    if name == 'vintage_450k':
        from .vintage_450k import dataset
        return dataset
    elif name == 'wikift':
        from .wikift import dataset
        return dataset
    else:
        raise ValueError(f'Invalid dataset name: {name}')


__all__ = [
    'get_dataset',
]
