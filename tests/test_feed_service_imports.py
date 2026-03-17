from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_feed_worker_imports_from_repo_root() -> None:
    from workflows.feed.worker import SUPPORTED_DATASETS

    assert SUPPORTED_DATASETS == {'arxiv', 'medpub'}


def test_services_api_imports_bind_to_api_package() -> None:
    from services.api.auth import api_keys, usage, gemini
    from services.api.lib import agent, sitemaps

    assert api_keys.execute_query_async.__module__ == 'services.api.lib.db'
    assert usage.get_pool_async.__module__ == 'services.api.lib.db'
    assert agent.current_gemini_token is gemini.current_gemini_token
    assert sitemaps.execute_query_async.__module__ == 'services.api.lib.db'
