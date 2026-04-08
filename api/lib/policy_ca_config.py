from lib.retrieval import policy_ca_config as _policy_ca_config

for _name in dir(_policy_ca_config):
    if not _name.startswith('_'):
        globals()[_name] = getattr(_policy_ca_config, _name)

__all__ = [name for name in globals() if not name.startswith('_')]
