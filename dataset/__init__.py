def get_dataset(name):
    match name:
        case 'vintage_450k':
            from .vintage_450k import dataset
            return dataset
        case 'cc12m' | 'cc12m_cleaned' | 'cc12m_woman':
            from .dataset import init
            return init(name)
        case 'wikift':
            from .wikift import dataset
            return dataset
    raise ValueError(f'Invalid dataset name: {name}')


__all__ = [
    'get_dataset',
]
