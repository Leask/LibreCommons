import asyncio
import base64
import threading
from types import SimpleNamespace

from lib.ocr import decode_ocr_image, ocr


def test_decode_ocr_image_parses_data_url():
    data = b'fake-image'
    encoded = base64.b64encode(data).decode('ascii')

    decoded, content_type = decode_ocr_image(
        f'data:image/jpeg;base64,{encoded}',
    )

    assert decoded == data
    assert content_type == 'image/jpeg'


def test_ocr_text_only_merges_markdown(monkeypatch):
    monkeypatch.setenv('AZURE_OCR_ENDPOINT', 'https://ocr.example.test')
    monkeypatch.setenv('AZURE_OCR_API_KEY', 'test-key')
    monkeypatch.setattr(
        'lib.ocr.get_pdf_data_urls',
        lambda file_input, **kwargs: [
            'data:application/pdf;base64,AAA'
        ],
    )

    async def fake_upstream_operation(spec, callback):
        del spec, callback
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                'pages': [
                    {'markdown': 'page one'},
                    {'markdown': 'page two'},
                ],
            },
        )

    monkeypatch.setattr(
        'lib.ocr.run_upstream_operation',
        fake_upstream_operation,
    )

    result = asyncio.run(ocr(b'%PDF-1.7', text_only=True))

    assert result == 'page one\n\npage two'


def test_ocr_pdf_preprocessing_does_not_block_event_loop(monkeypatch):
    monkeypatch.setenv('AZURE_OCR_ENDPOINT', 'https://ocr.example.test')
    monkeypatch.setenv('AZURE_OCR_API_KEY', 'test-key')
    release = threading.Event()

    def blocking_pdf_preprocessing(file_input, **kwargs):
        del file_input, kwargs
        assert release.wait(timeout=1.0)
        return ['data:application/pdf;base64,AAA']

    monkeypatch.setattr(
        'lib.ocr.get_pdf_data_urls',
        blocking_pdf_preprocessing,
    )

    async def fake_upstream_operation(spec, callback):
        del spec, callback
        return SimpleNamespace(
            status_code=200,
            json=lambda: {'pages': [{'markdown': 'ready'}]},
        )

    monkeypatch.setattr(
        'lib.ocr.run_upstream_operation',
        fake_upstream_operation,
    )

    async def run_test():
        loop = asyncio.get_running_loop()
        loop.call_later(0.02, release.set)
        return await ocr(b'%PDF-1.7', text_only=True)

    assert asyncio.run(run_test()) == 'ready'
