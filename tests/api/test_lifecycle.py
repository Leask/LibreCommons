import pytest

import api.lifecycle as lifecycle


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_api_lifecycle_initializes_shared_resources(monkeypatch):
    calls: list[str] = []

    def fake_ensure_reranker_ready():
        calls.append('reranker')

    async def fake_init_db(**kwargs):
        del kwargs
        calls.append('init_db')

    async def fake_ensure_ii42_indexes_ready():
        calls.append('ii42')

    async def fake_initialize_upstream_egress_identity():
        calls.append('egress')

    async def fake_verify_api_runtime_schema():
        calls.append('runtime_schema')

    monkeypatch.setattr(
        lifecycle,
        'ensure_reranker_ready',
        fake_ensure_reranker_ready,
    )
    monkeypatch.setattr(lifecycle, 'init_db', fake_init_db)
    monkeypatch.setattr(
        lifecycle,
        'ensure_ii42_indexes_ready',
        fake_ensure_ii42_indexes_ready,
    )
    monkeypatch.setattr(
        lifecycle,
        'initialize_upstream_egress_identity',
        fake_initialize_upstream_egress_identity,
    )
    monkeypatch.setattr(
        lifecycle,
        'verify_api_runtime_schema',
        fake_verify_api_runtime_schema,
    )

    await lifecycle.init()

    assert calls == [
        'reranker',
        'egress',
        'init_db',
        'ii42',
        'runtime_schema',
    ]


@pytest.mark.anyio
async def test_ii42_readiness_checks_every_read_node(monkeypatch):
    captured_values: list[tuple] = []
    contract = lifecycle.II42IndexContract(
        definition_fragment='USING ii42 (content)',
        predicate_columns=('content',),
        reloptions={'sae': 'true'},
    )

    monkeypatch.setattr(
        lifecycle,
        'required_ii42_contracts',
        lambda: {'commons.ready_idx': contract},
    )

    async def fake_execute_query_on_all_read_pools(sql, values=None):
        assert 'ii42_index_status' in sql
        assert 'HAS_FUNCTION_PRIVILEGE' in sql
        captured_values.append(values)
        return [
            {
                'node_label': '0 (primary:5432)',
                'rows': [{
                    'index_name': 'commons.ready_idx',
                    'exists': True,
                    'valid': True,
                    'ready': True,
                    'query_ready': True,
                    'blocker': 'none',
                    'extension_version': '0.2.5',
                    'query_api_ready': True,
                    'missing_query_signatures': [],
                    'reloptions': ['sae=true'],
                    'index_definition': 'USING ii42 (content)',
                    'predicate': "btrim(COALESCE(content, '')) <> ''",
                }],
            },
            {
                'node_label': '1 (replica:5432)',
                'rows': [{
                    'index_name': 'commons.ready_idx',
                    'exists': True,
                    'valid': True,
                    'ready': True,
                    'query_ready': True,
                    'blocker': 'none',
                    'extension_version': '0.2.5',
                    'query_api_ready': True,
                    'missing_query_signatures': [],
                    'reloptions': ['sae=true'],
                    'index_definition': 'USING ii42 (content)',
                    'predicate': "btrim(COALESCE(content, '')) <> ''",
                }],
            },
        ]

    monkeypatch.setattr(
        lifecycle,
        'execute_query_on_all_read_pools',
        fake_execute_query_on_all_read_pools,
    )

    await lifecycle.ensure_ii42_indexes_ready()

    assert captured_values == [(
        ['commons.ready_idx'],
        list(lifecycle.REQUIRED_II42_QUERY_SIGNATURES),
    )]


@pytest.mark.anyio
async def test_ii42_readiness_fails_closed(monkeypatch):
    contract = lifecycle.II42IndexContract(
        definition_fragment='USING ii42 (content)',
        predicate_columns=('content',),
        reloptions={'sae': 'true'},
    )
    monkeypatch.setattr(
        lifecycle,
        'required_ii42_contracts',
        lambda: {'commons.missing_idx': contract},
    )

    async def fake_execute_query_on_all_read_pools(sql, values=None):
        del sql, values
        return [{
            'node_label': '1 (replica:5432)',
            'rows': [{
                'index_name': 'commons.missing_idx',
                'exists': False,
                'query_api_ready': True,
                'missing_query_signatures': [],
                'query_ready': None,
                'blocker': None,
            }],
        }]

    monkeypatch.setattr(
        lifecycle,
        'execute_query_on_all_read_pools',
        fake_execute_query_on_all_read_pools,
    )

    with pytest.raises(
        RuntimeError,
        match='II42 query contract or indexes are not ready',
    ):
        await lifecycle.ensure_ii42_indexes_ready()


@pytest.mark.anyio
async def test_ii42_readiness_rejects_missing_query_api(monkeypatch):
    contract = lifecycle.II42IndexContract(
        definition_fragment='USING ii42 (content)',
        predicate_columns=('content',),
        reloptions={'sae': 'true'},
    )
    monkeypatch.setattr(
        lifecycle,
        'required_ii42_contracts',
        lambda: {'commons.ready_idx': contract},
    )

    missing_signature = 'ii42_query(regclass,text,tid[],integer)'

    async def fake_execute_query_on_all_read_pools(sql, values=None):
        del sql, values
        return [{
            'node_label': '0 (primary:5432)',
            'rows': [{
                'index_name': 'commons.ready_idx',
                'exists': True,
                'valid': True,
                'ready': True,
                'query_ready': True,
                'blocker': 'none',
                'extension_version': '0.2.5',
                'query_api_ready': False,
                'missing_query_signatures': [missing_signature],
                'reloptions': ['sae=true'],
                'index_definition': 'USING ii42 (content)',
                'predicate': "btrim(COALESCE(content, '')) <> ''",
            }],
        }]

    monkeypatch.setattr(
        lifecycle,
        'execute_query_on_all_read_pools',
        fake_execute_query_on_all_read_pools,
    )

    with pytest.raises(RuntimeError) as exc_info:
        await lifecycle.ensure_ii42_indexes_ready()

    assert missing_signature in str(exc_info.value)


@pytest.mark.anyio
async def test_ii42_readiness_rejects_wrong_profile(monkeypatch):
    contract = lifecycle.II42IndexContract(
        definition_fragment=(
            'USING ii42 (content) INCLUDE (document_id)'
        ),
        predicate_columns=('content',),
        reloptions={
            'runtime_precision': 'fp16',
            'semantic_impact_precision': 'u8',
            'semantic_alpha_mass': '0.5',
        },
    )
    monkeypatch.setattr(
        lifecycle,
        'required_ii42_contracts',
        lambda: {'commons.bad_profile_idx': contract},
    )

    async def fake_execute_query_on_all_read_pools(sql, values=None):
        del sql, values
        return [{
            'node_label': '0 (primary:5432)',
            'rows': [{
                'index_name': 'commons.bad_profile_idx',
                'exists': True,
                'valid': True,
                'ready': True,
                'query_ready': True,
                'blocker': 'none',
                'extension_version': '0.2.5',
                'query_api_ready': True,
                'missing_query_signatures': [],
                'reloptions': [
                    'runtime_precision=fp16',
                    'semantic_impact_precision=f32',
                    'semantic_alpha_mass=1',
                ],
                'index_definition': 'USING ii42 (content)',
                'predicate': "btrim(COALESCE(content, '')) <> ''",
            }],
        }]

    monkeypatch.setattr(
        lifecycle,
        'execute_query_on_all_read_pools',
        fake_execute_query_on_all_read_pools,
    )

    with pytest.raises(RuntimeError) as exc_info:
        await lifecycle.ensure_ii42_indexes_ready()

    message = str(exc_info.value)
    assert 'definition-mismatch' in message
    assert 'semantic_impact_precision=f32' in message
    assert 'semantic_alpha_mass=1' in message


@pytest.mark.parametrize(
    ('alpha', 'valid'),
    [
        ('0.5', True),
        ('0.50', True),
        ('5e-1', True),
        ('0.5001', False),
        ('1', False),
        ('NaN', False),
        ('invalid', False),
        (None, False),
    ],
)
def test_readiness_compares_numeric_reloptions_by_value(alpha, valid):
    contract = lifecycle.II42IndexContract(
        definition_fragment='USING ii42 (content)',
        predicate_columns=('content',),
        reloptions={'semantic_alpha_mass': '0.5'},
    )
    row = {
        'extension_version': lifecycle.REQUIRED_II42_VERSION,
        'valid': True,
        'ready': True,
        'query_ready': True,
        'index_definition': 'USING ii42 (content)',
        'predicate': "btrim(COALESCE(content, '')) <> ''",
        'reloptions': [] if alpha is None else [f'semantic_alpha_mass={alpha}'],
    }
    problems = lifecycle._contract_problems(row, contract)
    if valid:
        assert problems == []
    else:
        assert len(problems) == 1
        assert problems[0].startswith('reloptions(semantic_alpha_mass=')
