import asyncio

from lib import ocr as ocr_module


class _FakeResponse:
    def __init__(self, chunk_id):
        self.status_code = 200
        self._chunk_id = chunk_id
        self.text = ''

    def json(self):
        return {'pages': [{'markdown': f'chunk-{self._chunk_id}'}]}


class _FakeClient:
    active_posts = 0
    max_active_posts = 0
    posted_urls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _tb):
        return False

    async def post(self, api_url, headers=None, json=None, timeout=None):
        _FakeClient.active_posts += 1
        _FakeClient.max_active_posts = max(
            _FakeClient.max_active_posts,
            _FakeClient.active_posts,
        )
        url = json['document']['document_url']
        _FakeClient.posted_urls.append(url)
        await asyncio.sleep(0)
        response = _FakeResponse(url.rsplit('/', 1)[-1])
        _FakeClient.active_posts -= 1
        return response


def test_ocr_processes_chunks_serially(monkeypatch):
    monkeypatch.setenv('AZURE_OCR_ENDPOINT', 'https://example.test/ocr')
    monkeypatch.setenv('AZURE_OCR_API_KEY', 'test-key')
    monkeypatch.setattr(
        ocr_module,
        'get_pdf_data_urls',
        lambda _, **kwargs: [
            'https://chunks.test/one',
            'https://chunks.test/two',
            'https://chunks.test/three',
        ],
    )

    _FakeClient.active_posts = 0
    _FakeClient.max_active_posts = 0
    _FakeClient.posted_urls = []

    monkeypatch.setattr(
        ocr_module.httpx,
        'AsyncClient',
        lambda: _FakeClient(),
    )

    async def fake_upstream_operation(spec, callback):
        # This test checks OCR sequencing, not the database-backed gate.
        del spec
        return await callback()

    monkeypatch.setattr(
        ocr_module,
        'run_upstream_operation',
        fake_upstream_operation,
    )

    result = asyncio.run(ocr_module.ocr(b'pdf-bytes', text_only=True))

    assert _FakeClient.posted_urls == [
        'https://chunks.test/one',
        'https://chunks.test/two',
        'https://chunks.test/three',
    ]
    assert _FakeClient.max_active_posts == 1
    assert result == 'chunk-one\n\nchunk-two\n\nchunk-three'
