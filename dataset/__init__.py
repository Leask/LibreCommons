def get_dataset(name):
    match name:
        case 'cc12m' | 'cc12m_cleaned' | 'cc12m_woman' | 'vintage-450k':
            from .dataset import init
            return init(name)
        case 'wikift':
            from .wikift import dataset
            return dataset
    raise ValueError(f'Invalid dataset name: {name}')


__all__ = [
    'get_dataset',
]
