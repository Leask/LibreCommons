import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv


os.environ['GRPC_ENABLE_FORK_SUPPORT'] = '0'
os.environ['GRPC_POLL_STRATEGY'] = 'poll'


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ROOT_ENV_PATH = PROJECT_ROOT / '.env'
ROOT_ENV_EXAMPLE_PATH = PROJECT_ROOT / '.env.example'
DIMENSION = 768


def handle_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    if 'grpc' in str(exc_value).lower():
        return

    sys.__excepthook__(exc_type, exc_value, exc_traceback)


sys.excepthook = handle_exception


class GlobalConfig:
    LOG_LEVEL = logging.INFO
    VERSION = '1.0.0'
    DEBUG = False
    DRYRUN = False

    @classmethod
    def set_log_level(cls, level: int):
        cls.LOG_LEVEL = level
        logging.getLogger().setLevel(level)
        if level == logging.DEBUG:
            cls.DEBUG = True

    @classmethod
    def set_dryrun(cls, dryrun: bool):
        cls.DRYRUN = dryrun


def load_root_env(*, override: bool = False) -> Path:
    if ROOT_ENV_PATH.exists():
        load_dotenv(dotenv_path=ROOT_ENV_PATH, override=override)
    return ROOT_ENV_PATH


__all__ = [
    'DIMENSION',
    'GlobalConfig',
    'PROJECT_ROOT',
    'ROOT_ENV_EXAMPLE_PATH',
    'ROOT_ENV_PATH',
    'handle_exception',
    'load_root_env',
]
