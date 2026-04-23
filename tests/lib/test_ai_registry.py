from lib.llm import (
    _build_responses_tool_specs,
    _build_tool_list,
    register_tool,
    tools,
)
from lib.arxiv import query_arxiv_tool
from lib.prompts import build_main_agent_system_instruction
from lib.tools import get_current_time, get_knowledge_cutoff_date


def test_register_tool_deduplicates_by_function_name():
    original_tools = list(tools)

    def sample_tool(value: str) -> str:
        return value

    try:
        register_tool(sample_tool)
        register_tool(sample_tool)

        registered = [
            t for t in tools if getattr(t, '__name__', None) == 'sample_tool'
        ]
        assert len(registered) == 1
    finally:
        tools[:] = original_tools


def test_build_tool_list_keeps_custom_tools():
    original_tools = list(tools)

    def sample_tool(value: str) -> str:
        return value

    try:
        tools[:] = []
        register_tool(sample_tool)

        configured_tools = _build_tool_list()

        assert any(callable(tool) and tool is sample_tool for tool in configured_tools)
    finally:
        tools[:] = original_tools


def test_build_responses_tool_specs_include_web_search_and_custom_tools():
    original_tools = list(tools)

    def sample_tool(value: str) -> str:
        return value

    try:
        tools[:] = []
        register_tool(sample_tool)

        configured_tools, _ = _build_responses_tool_specs()

        assert any(tool.get('type') == 'web_search' for tool in configured_tools)
        assert any(
            tool.get('type') == 'function'
            and tool.get('name') == 'sample_tool'
            for tool in configured_tools
        )
    finally:
        tools[:] = original_tools


def test_build_responses_tool_specs_keep_optional_fields_optional():
    original_tools = list(tools)

    def sample_tool(optional_value: str | None = None) -> str:
        return optional_value or ''

    try:
        tools[:] = []
        register_tool(sample_tool)

        configured_tools, _ = _build_responses_tool_specs()
        function_tool = next(
            tool
            for tool in configured_tools
            if tool.get('type') == 'function'
            and tool.get('name') == 'sample_tool'
        )

        assert 'strict' not in function_tool
        assert function_tool['parameters'].get('required') in (None, [])
    finally:
        tools[:] = original_tools


def test_query_arxiv_tool_schema_exposes_compact_filter_fields():
    original_tools = list(tools)

    try:
        tools[:] = []
        register_tool(query_arxiv_tool)

        configured_tools, _ = _build_responses_tool_specs()
        function_tool = next(
            tool
            for tool in configured_tools
            if tool.get('type') == 'function'
            and tool.get('name') == 'query_arxiv_tool'
        )
        parameters = function_tool['parameters']

        assert 'strict' not in function_tool
        assert list(parameters['properties'].keys()) == [
            'query',
            'max_results',
            'categories',
            'organizations',
            'date_range_start',
            'date_range_end',
        ]
        assert parameters['required'] == ['query', 'max_results']
        assert parameters['properties']['categories']['default'] is None
        assert parameters['properties']['organizations']['default'] is None
        assert parameters['properties']['date_range_start']['default'] is None
        assert parameters['properties']['date_range_end']['default'] is None
    finally:
        tools[:] = original_tools


def test_time_and_cutoff_tools_expose_self_describing_schemas():
    original_tools = list(tools)

    try:
        tools[:] = []
        register_tool(get_current_time)
        register_tool(get_knowledge_cutoff_date)

        configured_tools, tool_map = _build_responses_tool_specs()
        function_tools = {
            tool['name']: tool
            for tool in configured_tools
            if tool.get('type') == 'function'
        }

        assert tool_map['get_current_time'] is get_current_time
        assert tool_map['get_knowledge_cutoff_date'] is (
            get_knowledge_cutoff_date
        )
        assert 'current time' in function_tools[
            'get_current_time'
        ]['description']
        assert 'knowledge cutoff' in function_tools[
            'get_knowledge_cutoff_date'
        ]['description']
        assert function_tools['get_current_time']['parameters'].get(
            'required'
        ) in (None, [])
        assert function_tools['get_knowledge_cutoff_date'][
            'parameters'
        ].get('required') in (None, [])
    finally:
        tools[:] = original_tools


def test_main_agent_prompt_does_not_embed_dynamic_time_values():
    prompt = build_main_agent_system_instruction(max_authors_and_orgs=10)

    assert 'Currently system datetime is' not in prompt
    assert 'Your knowledge cutoff dates are' not in prompt
    assert '`get_current_time` tool' in prompt
    assert '`get_knowledge_cutoff_date` tool' in prompt
