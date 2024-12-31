def get_dataset(name, i2d=False):
    match name:
        case 'wikift':
            from .wikift import dataset
            return dataset
        case _:
            from .dataset import init
            return init(name, i2d)


__all__ = [
    'get_dataset',
]
