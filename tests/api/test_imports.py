import pytest

from api import agent, sitemaps
from api.auth import api_keys, llm, usage
import lib.llm as shared_llm
from lib import tools


pytestmark = pytest.mark.unit


def test_api_modules_bind_to_flattened_packages() -> None:
    assert api_keys.execute_query.__module__ == 'lib.db'
    assert usage.get_pool.__module__ == 'lib.db'
    assert agent.current_llm_api_key is llm.current_llm_api_key
    assert sitemaps.execute_query.__module__ == 'lib.db'
    assert tools.get_meta_by_id.__module__ == 'lib.tools'
    assert any(
        getattr(tool, '__name__', None) == 'query_github_tool'
        for tool in shared_llm.tools
    )
