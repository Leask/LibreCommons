from lib.ai import _build_responses_tool_specs, _build_tool_list, register_tool, tools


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
