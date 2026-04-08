import os


DEFAULT_POLICY_CA_SCHEMA = 'sage_us_ca'
POLICY_CA_SCHEMA = os.getenv(
    'POLICY_CA_SCHEMA',
    DEFAULT_POLICY_CA_SCHEMA,
).strip() or DEFAULT_POLICY_CA_SCHEMA


def policy_ca_table(table_name: str) -> str:
    return f'{POLICY_CA_SCHEMA}.{table_name}'
