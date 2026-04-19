SCHEMA = 'commons'


def schema_name(name: str) -> str:
    return f'{SCHEMA}.{name}'


def table_name(name: str) -> str:
    return schema_name(name)


def index_name(name: str) -> str:
    return schema_name(name)
