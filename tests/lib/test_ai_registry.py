from lib.llm import (
    _build_responses_tool_specs,
    _build_tool_list,
    register_tool,
    tools,
)
from lib.policy import PolicyJurisdiction, QueryConfigurationPolicy
from lib.prompts import build_main_agent_system_instruction
from lib.tools import (
    get_current_time,
    get_knowledge_cutoff_date,
    query_arxiv_tool,
    query_github_tool,
    query_policy_tool,
)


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
            'topic',
            'max_results',
            'categories',
            'organizations',
            'date_range_start',
            'date_range_end',
        ]
        assert parameters['required'] == ['topic', 'max_results']
        assert parameters['properties']['topic']['type'] == 'array'
        assert parameters['properties']['categories']['default'] is None
        assert parameters['properties']['organizations']['default'] is None
        assert parameters['properties']['date_range_start']['default'] is None
        assert parameters['properties']['date_range_end']['default'] is None
        assert 'cs.AI' in function_tool['description']
        assert 'Computer Vision and Pattern Recognition' in (
            function_tool['description']
        )
        assert 'Use carefully' in (
            parameters['properties']['categories']['description']
        )
    finally:
        tools[:] = original_tools


def test_query_policy_tool_schema_exposes_jurisdiction_filter():
    original_tools = list(tools)

    try:
        tools[:] = []
        register_tool(query_policy_tool)

        configured_tools, _ = _build_responses_tool_specs()
        function_tool = next(
            tool
            for tool in configured_tools
            if tool.get('type') == 'function'
            and tool.get('name') == 'query_policy_tool'
        )
        parameters = function_tool['parameters']

        assert list(parameters['properties'].keys()) == [
            'topic',
            'max_results',
            'jurisdictions',
        ]
        assert parameters['required'] == ['topic', 'max_results']
        assert parameters['properties']['topic']['type'] == 'array'
        assert parameters['properties']['jurisdictions']['default'] is None
        jurisdiction_schema = parameters['properties']['jurisdictions']
        jurisdiction_items = jurisdiction_schema['anyOf'][0]['items']
        assert jurisdiction_items['$ref'] == '#/$defs/PolicyJurisdiction'
        assert parameters['$defs']['PolicyJurisdiction']['enum'] == [
            'US-CA',
            'US-TX',
            'US-WA',
        ]
        jurisdiction_description = (
            parameters['properties']['jurisdictions']['description']
        )
        assert 'US-CA' in jurisdiction_description
        assert 'US-TX' in jurisdiction_description
        assert 'US-WA' in jurisdiction_description
    finally:
        tools[:] = original_tools


def test_query_github_tool_schema_exposes_repo_filters():
    original_tools = list(tools)

    try:
        tools[:] = []
        register_tool(query_github_tool)

        configured_tools, _ = _build_responses_tool_specs()
        function_tool = next(
            tool
            for tool in configured_tools
            if tool.get('type') == 'function'
            and tool.get('name') == 'query_github_tool'
        )
        parameters = function_tool['parameters']

        assert list(parameters['properties'].keys()) == [
            'topic',
            'max_results',
            'repos',
            'branch',
        ]
        assert parameters['required'] == ['topic', 'max_results']
        assert parameters['properties']['topic']['type'] == 'array'
        assert parameters['properties']['repos']['default'] is None
        assert parameters['properties']['branch']['default'] is None
        assert 'chunk-first' in function_tool['description']
        assert 'owner/repo' in parameters['properties']['repos'][
            'description'
        ]
    finally:
        tools[:] = original_tools


def test_policy_jurisdiction_schema_is_enum_but_runtime_is_lenient():
    config = QueryConfigurationPolicy(
        jurisdictions=['us-wa', 'tx', 'POLICY:US-CA:example']
    )

    assert config.jurisdictions == [
        PolicyJurisdiction.US_WA,
        PolicyJurisdiction.US_TX,
        PolicyJurisdiction.US_CA,
    ]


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
    assert 'resolve relative date ranges for searches' in prompt
    assert 'recent three' in prompt
    assert 'last six months' in prompt
    assert 'local database is not sufficient' in prompt
    assert 'latest external' in prompt
    assert 'current developments in' in prompt


def test_main_agent_prompt_uses_source_specific_count_labels():
    prompt = build_main_agent_system_instruction(max_authors_and_orgs=10)

    assert '- Citation count: {citation_count}' in prompt
    assert 'Only render when citation_count > 0.' in prompt
    assert 'Reference count: {{reference_count}}' not in prompt
    assert 'PMCID:{{id}}' not in prompt
    assert 'PMCID:{id}' not in prompt
    assert 'Cite as: [{id}, PMID:{extended.pmid}, DOI:{doi}]' in prompt
    assert 'PMID:{extended.pmid}' in prompt


def test_main_agent_prompt_requires_paper_ids_in_any_output_structure():
    prompt = build_main_agent_system_instruction(max_authors_and_orgs=10)

    assert 'keep at least that paper\'s unified ID in the same entry' in prompt
    assert 'may omit other metadata when it is not needed' in prompt
    assert 'changing the output structure' in prompt


def test_main_agent_prompt_explains_publish_date_precision():
    prompt = build_main_agent_system_instruction(max_authors_and_orgs=10)

    assert 'Format `publish_date` into a human-readable date' in prompt
    assert '`YYYY-MM-DD` means an exact date' in prompt
    assert '`YYYY-MM-00` means year and month only' in prompt
    assert '`YYYY-00-00` means year only' in prompt
    assert 'Do not invent missing month or day values' in prompt


def test_main_agent_prompt_keeps_corpus_routing_concise():
    prompt = build_main_agent_system_instruction(max_authors_and_orgs=10)

    assert 'Corpus routing guidance:' in prompt
    assert 'arXiv contains research papers' in prompt
    assert 'PubMed contains biomedical and life-science literature' in prompt
    assert 'policy corpus contains US state public-sector' in prompt
    assert 'California, Texas, and Washington' in prompt
    assert 'increase BM25 weight' not in prompt
    assert 'uneven embedding coverage' not in prompt


def test_main_agent_prompt_describes_hybrid_search_queries():
    prompt = build_main_agent_system_instruction(max_authors_and_orgs=10)

    assert 'hybrid vector and BM25' in prompt
    assert 'concise keywords, exact phrases, or' in prompt
    assert 'natural-language descriptions' in prompt


def test_main_agent_prompt_summarizes_document_retrieval_tools():
    prompt = build_main_agent_system_instruction(max_authors_and_orgs=10)

    assert 'metadata and markdown for a known unified document ID' in prompt
    assert 'Given a known document ID, search its text chunks' in prompt
    assert 'hybrid semantic and' in prompt
    assert 'keyword matching' in prompt
    assert 'close reading and follow-up' in prompt
    assert 'questions' in prompt
    assert 'Retrieve structured metadata for a research paper' not in prompt
    assert 'Retrieve markdown summaries for a research paper' not in prompt
