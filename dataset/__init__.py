def get_dataset(name, i2d=False):
    match name:
        case _:
            from .dataset import init
            return init(name, i2d)


__all__ = [
    'get_dataset',
]
