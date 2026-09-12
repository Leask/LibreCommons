"""Verify search language independently of the user's reply language."""

import asyncio
import re
from uuid import uuid4

import httpx
import pytest
from a2a.client import ClientConfig, create_client
from a2a.helpers import new_text_message
from a2a.types import Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict

import lib.llm as llm


pytestmark = pytest.mark.llm
CJK = re.compile(r'[\u4e00-\u9fff]')
CYRILLIC = re.compile(r'[А-Яа-я]')


@pytest.fixture(scope='module')
def refine_runner():
    # The real service keeps its client on one event loop. Direct tests must
    # also close the client on that loop, rather than reuse it after run().
    with pytest.MonkeyPatch.context() as patch, asyncio.Runner() as runner:
        patch.setattr(llm, '_default_client', None)
        try:
            yield runner
        finally:
            if llm._default_client is not None:
                runner.run(llm._default_client.close())


def completed_tools(value):
    if isinstance(value, dict):
        if value.get('tool') and value.get('status') == 'completed':
            yield value
        for child in value.values():
            yield from completed_tools(child)
    elif isinstance(value, list):
        for child in value:
            yield from completed_tools(child)


@pytest.mark.parametrize(
    ('topic', 'policy'),
    [
        ('圖神經網絡的顯卡記憶體最佳化', False),
        ('微膠細胞炎症', False),
        ('哈薩克斯坦法律：защита персональных данных', True),
    ],
)
def test_live_refine_search_language(topic, policy, caplog, refine_runner):
    topics = refine_runner.run(llm.refine_query(
        topic, allow_original_language=policy,
    ))
    assert len(topics) > 1, topics
    assert all(isinstance(item, str) and item.strip() for item in topics)
    assert not any(CJK.search(item) for item in topics), topics
    assert any(re.search('[a-zA-Z]', item) for item in topics), topics
    if policy:
        assert any(CYRILLIC.search(item) for item in topics), topics
    assert 'Failed to refine query' not in caplog.text


@pytest.mark.e2e
@pytest.mark.full_flow
@pytest.mark.parametrize(
    ('prompt', 'tool', 'id_pattern', 'policy'),
    [
        ('在 arXiv 找兩篇關於圖神經網絡顯卡記憶體最佳化的論文。',
         'query_arxiv_tool', r'arXiv:\S+', False),
        ('在 PubMed 找兩篇關於微膠細胞炎症的論文。',
         'query_pubmed_tool', r'PMCID:PMC\d+', False),
        ('在本地哈薩克斯坦法律語料查「защита персональных данных」，'
         '保留原文詞組，找兩份文件。',
         'query_policy_tool', r'Policy:KZ:[0-9a-f-]{36}', True),
    ],
)
def test_chinese_question_searches_in_expected_language(
    api_server, prompt, tool, id_pattern, policy,
):
    async def exercise():
        async with httpx.AsyncClient(timeout=180) as http:
            client = await create_client(
                f'http://127.0.0.1:{api_server.port}/api/a2a/',
                client_config=ClientConfig(
                    httpx_client=http, streaming=True, polling=False,
                ),
            )
            calls = []
            answer = ''
            try:
                async for event in client.send_message(SendMessageRequest(
                    message=new_text_message(
                        prompt + '簡短介紹並保留 unified ID，不使用網頁搜尋。',
                        context_id=str(uuid4()), role=Role.ROLE_USER,
                    ),
                )):
                    calls.extend(completed_tools(MessageToDict(event)))
                    if event.WhichOneof('payload') == 'artifact_update':
                        update = event.artifact_update
                        if update.artifact.artifact_id == 'answer':
                            text = ''.join(p.text for p in update.artifact.parts)
                            answer = answer + text if update.append else text
            finally:
                await client.close()
            searches = [call for call in calls if call['tool'] == tool]
            assert searches, calls
            topics = [item for call in searches for item in call['input']['topic']]
            assert topics and all(isinstance(item, str) for item in topics)
            assert not any(CJK.search(item) for item in topics), topics
            if policy:
                assert any(CYRILLIC.search(item) for item in topics), topics
            else:
                assert not any(CYRILLIC.search(item) for item in topics), topics
            assert len(CJK.findall(answer)) > 15, answer
            assert re.search(id_pattern, answer), answer

    asyncio.run(exercise())
