from lib.agent import register_tool, tools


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
