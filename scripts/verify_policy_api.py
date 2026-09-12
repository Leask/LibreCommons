"""Exercise deployed policy APIs and optional live A2A conversations.

Uses only public HTTP interfaces, with no DB access or BYOK credentials.
The report retains model answers/tool events for human relevance review.
Passing structural checks alone does not establish legal accuracy.
"""

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, create_client
from a2a.helpers import new_text_message
from a2a.types import GetTaskRequest, Role, SendMessageRequest, TaskState
from google.protobuf.json_format import MessageToDict
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.policy_catalog import POLICY_CATALOG  # noqa: E402


SCENARIOS = {
    'US-CA': ('California', 'employment overtime wages'),
    'US-TX': ('Texas', 'water quality requirements'),
    'US-WA': ('Washington state', 'public records disclosure'),
    'US-FL': ('Florida', 'business licensing requirements'),
    'US-FL-MIAMI': ('the City of Miami', 'zoning development permits'),
    'US-FL-MIAMI-DADE': ('Miami-Dade County', 'business public register'),
    'US': ('US federal guidance', 'consumer protection guidance'),
    'SG': ('Singapore', 'personal data protection obligations'),
    'UK': ('the United Kingdom', 'employment rights regulations'),
    'KZ': ('the AIFC in Kazakhstan', 'AIFC financial services rules'),
    'EAEU': ('the Eurasian Economic Union', 'customs import regulations'),
    'EU': ('historical EUR-Lex', 'European Commission regulation'),
    'UN': ('the UN Security Council', 'peace security resolution'),
}
HEADERS = {'User-Agent': 'Commons-Release-Verification/1.0'}
IDENTIFIER = re.compile(r'Policy:[A-Z-]+:[0-9a-fA-F-]{36}')


def completed_tools(value):
    if isinstance(value, dict):
        if value.get('tool') and value.get('status') == 'completed':
            yield value
        for child in value.values():
            yield from completed_tools(child)
    elif isinstance(value, list):
        for child in value:
            yield from completed_tools(child)


class Verification:
    def __init__(self, base_url, report_path):
        self.base_url = base_url.rstrip('/')
        self.report_path = report_path
        self.report = {
            'base_url': self.base_url,
            'started_at': datetime.now(timezone.utc).isoformat(),
            'checks': [],
            'documents': {},
            'conversations': {},
        }

    def save(self):
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path.write_text(
            json.dumps(self.report, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )

    async def check(self, name, operation):
        started = time.perf_counter()
        record = {'name': name}
        try:
            record['evidence'] = await operation()
            record['passed'] = True
        except Exception as exc:
            record.update(passed=False, error=f'{type(exc).__name__}: {exc}')
        record['seconds'] = round(time.perf_counter() - started, 3)
        self.report['checks'].append(record)
        self.save()
        print(json.dumps(record, ensure_ascii=False), flush=True)

    async def request(self, http, method, path, **kwargs):
        response = await http.request(method, self.base_url + path, **kwargs)
        response.raise_for_status()
        return response.json()

    @staticmethod
    def payload(code, *, ai=False):
        return {
            'topic': SCENARIOS[code][1],
            'max_results': 3,
            'options': {
                'jurisdictions': [code],
                'refine_query': ai,
                'rerank': ai,
                'refresh': True,
            },
        }

    @staticmethod
    def validate_documents(documents, code=None):
        assert isinstance(documents, list) and documents, 'Empty results'
        assert len(documents) <= 3, len(documents)
        ids = [document['id'] for document in documents]
        assert len(ids) == len(set(ids)), ids
        for document in documents:
            assert IDENTIFIER.fullmatch(document['id']), document['id']
            if code:
                assert document['id'].startswith(f'Policy:{code}:')
            assert document['title'].strip(), document
            assert isinstance(document['extended'], dict)
            assert document['url_markdown'], document
        return ids

    async def rest(self, http, code):
        result = await self.request(
            http, 'POST', '/api/query/policy', json=self.payload(code),
        )
        documents = result['documents']
        ids = self.validate_documents(documents, code)
        self.report['documents'][code] = documents
        return {'ids': ids, 'titles': [d['title'] for d in documents]}

    async def document(self, http, code):
        document = self.report['documents'][code][0]
        identifier = document['id']
        encoded = quote(identifier.lower(), safe=':')
        meta = await self.request(http, 'GET', f'/api/meta/{encoded}')
        assert meta['paper']['id'] == identifier, meta
        assert meta['paper']['title'] == document['title'], meta
        markdown = await self.request(
            http, 'GET', f'/api/markdown/json/{encoded}',
        )
        content = markdown['markdown']
        assert '## Content' in content and len(content.strip()) > 100
        plain = await http.get(
            self.base_url + f'/api/markdown/plain/{encoded}',
        )
        plain.raise_for_status()
        assert plain.text == content, 'Plain/JSON markdown differs'
        return {'id': identifier, 'markdown_chars': len(content)}

    async def mcp(self, session, query_tool, markdown_tool, code):
        result = await session.call_tool(query_tool, self.payload(code))
        assert not result.isError, result
        documents = result.structuredContent['documents']
        ids = self.validate_documents(documents, code)
        rest_ids = [d['id'] for d in self.report['documents'][code]]
        assert ids == rest_ids, {'rest': rest_ids, 'mcp': ids}
        result = await session.call_tool(
            markdown_tool, {'identifier': ids[0]},
        )
        assert not result.isError, result
        content = result.structuredContent['markdown']
        assert '## Content' in content and len(content.strip()) > 100
        return {'ids': ids, 'markdown_chars': len(content)}

    async def public_checks(self):
        async with httpx.AsyncClient(
            timeout=120, headers=HEADERS, follow_redirects=True,
        ) as http:
            async def discovery():
                spec = await self.request(http, 'GET', '/openapi.json')
                codes = spec['components']['schemas'][
                    'PolicyJurisdiction']['enum']
                assert set(codes) == set(SCENARIOS), codes
                card = await self.request(
                    http, 'GET', '/api/a2a/.well-known/agent-card.json',
                )
                assert card['capabilities']['streaming']
                cutoff = await self.request(
                    http, 'GET', '/api/knowledge/cutoff',
                )
                assert cutoff['timezone'] == '+00:00'
                for item in POLICY_CATALOG:
                    assert f'policy_{item.key}_cutoff_date' in cutoff
                return {'codes': codes, 'cutoff': cutoff}

            await self.check('discovery', discovery)
            for code in SCENARIOS:
                await self.check(f'rest:{code}', lambda: self.rest(http, code))
                if code in self.report['documents']:
                    await self.check(
                        f'document:{code}', lambda: self.document(http, code),
                    )

            async def combined():
                payload = self.payload('SG')
                del payload['options']['jurisdictions']
                result = await self.request(
                    http, 'POST', '/api/query/policy', json=payload,
                )
                return self.validate_documents(result['documents'])

            await self.check('rest:all-corpora', combined)
            for code in ('SG', 'KZ', 'UK'):
                async def with_ai(code=code):
                    result = await self.request(
                        http, 'POST', '/api/query/policy',
                        json=self.payload(code, ai=True),
                    )
                    return self.validate_documents(result['documents'], code)
                await self.check(f'rest:refine-rerank:{code}', with_ai)

            async def invalid():
                payload = self.payload('SG')
                payload['options']['jurisdictions'] = ['XX-NOT-SUPPORTED']
                result = await http.post(
                    self.base_url + '/api/query/policy', json=payload,
                )
                assert result.status_code == 422, result.text
                payload = self.payload('SG')
                payload['topic'] = ['not a public string']
                result = await http.post(
                    self.base_url + '/api/query/policy', json=payload,
                )
                assert result.status_code == 422, result.text
                return 'Unsupported jurisdiction and non-string topic rejected'

            await self.check('invalid-inputs', invalid)
            await self.check('mcp:transport', lambda: self.mcp_checks(http))

    async def mcp_checks(self, http):
        async with streamable_http_client(
            self.base_url + '/api/mcp', http_client=http,
        ) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                query_tool = next(
                    t.name for t in tools if 'query_policy' in t.name
                )
                markdown_tool = next(
                    t.name for t in tools
                    if 'get_document_markdown' in t.name
                )
                for code in self.report['documents']:
                    await self.check(
                        f'mcp:{code}',
                        lambda: self.mcp(
                            session, query_tool, markdown_tool, code,
                        ),
                    )
                return {'query_tool': query_tool, 'markdown_tool': markdown_tool}

    async def conversation(self, code, *, multilingual=False):
        async with httpx.AsyncClient(timeout=240, headers=HEADERS) as http:
            client = await create_client(
                self.base_url + '/api/a2a/',
                client_config=ClientConfig(
                    httpx_client=http, streaming=True, polling=False,
                    accepted_output_modes=['text/plain'],
                ),
            )
            context = str(uuid4())
            transcript = {'context_id': context, 'turns': []}
            case_key = f'{code}:multilingual' if multilingual else code
            self.report['conversations'][case_key] = transcript

            async def ask(prompt):
                started = time.perf_counter()
                turn = {
                    'prompt': prompt, 'calls': [], 'answer': '', 'progress': [],
                }
                transcript['turns'].append(turn)
                task_id = None
                async for event in client.send_message(SendMessageRequest(
                    message=new_text_message(
                        prompt, context_id=context, role=Role.ROLE_USER,
                    ),
                )):
                    elapsed = round(time.perf_counter() - started, 3)
                    turn.setdefault('first_event_seconds', elapsed)
                    turn['calls'].extend(completed_tools(MessageToDict(event)))
                    name = event.WhichOneof('payload')
                    payload = getattr(event, name)
                    if name == 'artifact_update':
                        artifact = payload.artifact
                        if artifact.artifact_id == 'answer':
                            text = ''.join(part.text for part in artifact.parts)
                            if text:
                                turn.setdefault('first_text_seconds', elapsed)
                            turn['answer'] = (
                                turn['answer'] + text if payload.append else text
                            )
                    elif name == 'status_update':
                        turn['progress'].extend(
                            part.text for part in payload.status.message.parts
                            if part.text
                        )
                    task_id = (
                        payload.id if name == 'task'
                        else getattr(payload, 'task_id', task_id)
                    )
                turn['seconds'] = round(time.perf_counter() - started, 3)
                self.save()
                assert task_id, 'No task ID'
                task = await client.get_task(GetTaskRequest(id=task_id))
                assert task.status.state == TaskState.TASK_STATE_COMPLETED
                stored_answer = ''.join(
                    part.text for artifact in task.artifacts
                    if artifact.artifact_id == 'answer'
                    for part in artifact.parts
                )
                assert stored_answer == turn['answer'], 'Stored/streamed mismatch'
                return turn

            try:
                place, topic = SCENARIOS[code]
                prompt = (
                    f'Find two documents in our local corpus about {topic} '
                    f'in {place}. Explain briefly why they may be useful and '
                    'cite their exact unified IDs. Do not use web search or '
                    'assume historical material is current law.'
                )
                if multilingual:
                    prompt = (
                        '請在本地哈薩克斯坦語料中找兩份關於「защита '
                        'персональных данных」的文件。搜尋時保留這個原文'
                        '詞組，以中文簡短說明結果並保留每份文件的 unified ID。'
                        '不要使用網頁搜尋，不要假設歷史文件就是現行法律。'
                    )
                turn = await ask(prompt)
                searches = [
                    call for call in turn['calls']
                    if call['tool'] == 'query_policy_tool'
                ]
                assert searches, turn
                assert all(
                    isinstance(call['input']['topic'], list)
                    for call in searches
                )
                assert any(
                    code in (call['input'].get('jurisdictions') or [])
                    for call in searches
                ), searches
                if multilingual:
                    assert any(
                        re.search(r'[А-Яа-я]', item)
                        for call in searches for item in call['input']['topic']
                    ), searches
                    assert len(re.findall(r'[\u4e00-\u9fff]', turn['answer'])) > 15
                identifiers = list(dict.fromkeys(IDENTIFIER.findall(
                    turn['answer'],
                )))
                assert identifiers, turn['answer']
                assert all(
                    value.startswith(f'Policy:{code}:')
                    for value in identifiers
                ), identifiers
                for identifier in identifiers:
                    meta = await self.request(
                        http, 'GET', f'/api/meta/{quote(identifier, safe=":")}',
                    )
                    assert meta['paper']['id'] == identifier

                if code in ('SG', 'KZ', 'EU', 'US-FL-MIAMI-DADE'):
                    identifier = identifiers[0]
                    followup = await ask(
                        'For the first document you just cited, retrieve its '
                        'metadata and relevant passages from within it. '
                        'Explain one supported finding in two sentences and '
                        'include that same unified ID. Do not search again '
                        'across documents.'
                    )
                    for tool, parameter in (
                        ('get_meta_by_id', 'identifier'),
                        ('query_chunks_in_document', 'document_id'),
                    ):
                        assert any(
                            call['tool'] == tool
                            and call['input'][parameter].lower()
                            == identifier.lower()
                            for call in followup['calls']
                        ), followup
                    assert identifier in followup['answer'], followup
                if code == 'UN':
                    identifier = self.report['documents'][code][0]['id']
                    markdown = await self.request(
                        http, 'GET', '/api/markdown/json/'
                        + quote(identifier, safe=':'),
                    )
                    view = await ask(
                        f'Display the complete original document {identifier} '
                        'as Markdown. I want to read it, not a summary.'
                    )
                    assert any(
                        call['tool'] == 'fetch_markdown_by_id_for_view'
                        and call['input']['identifier'] == identifier
                        for call in view['calls']
                    ), view
                    assert markdown['markdown'] in view['answer']
                return {
                    'ids': identifiers,
                    'turn_seconds': [t['seconds'] for t in transcript['turns']],
                    'tools': [c['tool'] for t in transcript['turns']
                              for c in t['calls']],
                }
            finally:
                await client.close()

    async def paper_language(self, source):
        prompt = {
            'arxiv': '在 arXiv 找兩篇關於圖神經網絡顯卡記憶體最佳化的論文。',
            'pubmed': '在 PubMed 找兩篇關於微膠細胞炎症的論文。',
        }[source]
        started = time.perf_counter()
        turn = {'answer': '', 'calls': []}
        self.report['conversations'][source] = {'turns': [turn]}
        async with httpx.AsyncClient(timeout=180, headers=HEADERS) as http:
            client = await create_client(
                self.base_url + '/api/a2a/',
                client_config=ClientConfig(
                    httpx_client=http, streaming=True, polling=False,
                ),
            )
            try:
                async for event in client.send_message(SendMessageRequest(
                    message=new_text_message(
                        prompt + '簡短介紹並保留 unified ID，不使用網頁搜尋。',
                        context_id=str(uuid4()), role=Role.ROLE_USER,
                    ),
                )):
                    turn['calls'].extend(completed_tools(MessageToDict(event)))
                    if event.WhichOneof('payload') == 'artifact_update':
                        update = event.artifact_update
                        if update.artifact.artifact_id == 'answer':
                            text = ''.join(p.text for p in update.artifact.parts)
                            turn['answer'] = (
                                turn['answer'] + text if update.append else text
                            )
                turn['seconds'] = round(time.perf_counter() - started, 3)
                self.save()
                searches = [call for call in turn['calls']
                            if call['tool'] == f'query_{source}_tool']
                assert searches, turn
                topics = [item for call in searches
                          for item in call['input']['topic']]
                assert topics and all(isinstance(item, str) for item in topics)
                assert not any(re.search(r'[\u4e00-\u9fff]', t) for t in topics)
                assert len(re.findall(r'[\u4e00-\u9fff]', turn['answer'])) > 15
                pattern = r'arXiv:\S+' if source == 'arxiv' else r'PMCID:PMC\d+'
                assert re.search(pattern, turn['answer']), turn['answer']
                return {'topics': topics, 'seconds': turn['seconds']}
            finally:
                await client.close()

    async def run(self, llm):
        await self.public_checks()
        if llm:
            semaphore = asyncio.Semaphore(2)

            async def one(code):
                async with semaphore:
                    await self.check(
                        f'a2a:{code}', lambda: self.conversation(code),
                    )

            await asyncio.gather(*(one(code) for code in SCENARIOS))
            await self.check(
                'a2a:multilingual:KZ',
                lambda: self.conversation('KZ', multilingual=True),
            )
            for source in ('arxiv', 'pubmed'):
                await self.check(
                    f'a2a:english-search:{source}',
                    lambda: self.paper_language(source),
                )
        self.report['finished_at'] = datetime.now(timezone.utc).isoformat()
        self.save()
        return all(check['passed'] for check in self.report['checks'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument(
        '--llm', action='store_true',
        help='Also test live A2A routing, follow-ups and Markdown display.',
    )
    args = parser.parse_args()
    verification = Verification(args.base_url, args.report)
    return 0 if asyncio.run(verification.run(args.llm)) else 1


if __name__ == '__main__':
    raise SystemExit(main())
