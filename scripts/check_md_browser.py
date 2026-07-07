#!/usr/bin/env python3

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import socket
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import websockets


class CDPSession:
    def __init__(self, websocket_url: str) -> None:
        self.websocket_url = websocket_url
        self._next_id = 1
        self._pending: dict[tuple[str | None, int], asyncio.Future[Any]] = {}
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._websocket = None
        self._reader_task = None

    async def __aenter__(self) -> 'CDPSession':
        self._websocket = await websockets.connect(
            self.websocket_url,
            max_size=None,
        )
        self._reader_task = asyncio.create_task(self._reader())
        return self

    async def __aexit__(self, _exc_type, _exc, _tb) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader_task
        if self._websocket is not None:
            await self._websocket.close()

    async def _reader(self) -> None:
        assert self._websocket is not None
        async for raw_message in self._websocket:
            message = json.loads(raw_message)
            response_id = message.get('id')
            if response_id is not None:
                key = (message.get('sessionId'), response_id)
                future = self._pending.pop(key, None)
                if future is None and message.get('sessionId') is not None:
                    future = self._pending.pop((None, response_id), None)
                if future is not None and not future.done():
                    future.set_result(message)
                continue
            await self._events.put(message)

    async def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        assert self._websocket is not None
        response_id = self._next_id
        self._next_id += 1
        payload = {
            'id': response_id,
            'method': method,
            'params': params or {},
        }
        if session_id is not None:
            payload['sessionId'] = session_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[(session_id, response_id)] = future
        await self._websocket.send(json.dumps(payload))
        response = await future
        if 'error' in response:
            raise RuntimeError(f'CDP error for {method}: {response["error"]}')
        return response.get('result', {})

    async def wait_for_event(
        self,
        method: str,
        *,
        session_id: str | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f'Timed out waiting for {method}')
            event = await asyncio.wait_for(self._events.get(), timeout=remaining)
            if (
                event.get('method') == method
                and (
                    session_id is None
                    or event.get('sessionId') == session_id
                )
            ):
                return event


class QuietHTTPRequestHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Render-check markdown previews in Chrome via CDP.',
    )
    parser.add_argument(
        '--preview-summary',
        default='scripts/md_preview/render_summary.json',
        help='Path to preview render summary JSON.',
    )
    parser.add_argument(
        '--output',
        default='scripts/md_preview/browser_summary.json',
        help='Path to browser summary JSON.',
    )
    parser.add_argument(
        '--screenshots',
        default='scripts/md_preview/screenshots',
        help='Directory for failure screenshots.',
    )
    parser.add_argument(
        '--repo-root',
        default='.',
        help='Repository root served over HTTP.',
    )
    parser.add_argument(
        '--port',
        type=int,
        default=8765,
        help='Local HTTP port for previews.',
    )
    parser.add_argument(
        '--cdp-port',
        type=int,
        default=9222,
        help='Chrome DevTools Protocol port.',
    )
    return parser.parse_args()


def ensure_port_available(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sock.connect_ex(('127.0.0.1', port)) == 0:
            raise RuntimeError(f'Port {port} is already in use.')


def start_server(repo_root: Path, port: int) -> tuple[ThreadingHTTPServer, threading.Thread]:
    handler = partial(QuietHTTPRequestHandler, directory=str(repo_root))
    httpd = ThreadingHTTPServer(('127.0.0.1', port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


def open_json(url: str) -> dict[str, Any]:
    with urlopen(url) as response:
        return json.loads(response.read().decode('utf-8'))


def open_browser_target(cdp_port: int, url: str) -> dict[str, Any]:
    request = Request(
        f'http://127.0.0.1:{cdp_port}/json/new?{url}',
        method='PUT',
    )
    with urlopen(request) as response:
        return json.loads(response.read().decode('utf-8'))


async def check_previews(args: argparse.Namespace) -> dict[str, Any]:
    repo_root = Path(args.repo_root).resolve()
    preview_summary_path = Path(args.preview_summary).resolve()
    output_path = Path(args.output).resolve()
    screenshot_dir = Path(args.screenshots).resolve()
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    preview_summary = json.loads(preview_summary_path.read_text())
    preview_items = preview_summary['previews']
    target = open_browser_target(args.cdp_port, 'about:blank')
    websocket_url = target['webSocketDebuggerUrl']

    failures = []
    results = []
    target_id = target['id']

    async with CDPSession(websocket_url) as cdp:
        await cdp.call('Page.enable')
        await cdp.call('Runtime.enable')
        await cdp.call(
            'Emulation.setDeviceMetricsOverride',
            {
                'width': 1440,
                'height': 2400,
                'deviceScaleFactor': 1,
                'mobile': False,
            },
        )

        for index, item in enumerate(preview_items, start=1):
            preview_path = Path(item['html_path']).as_posix()
            url = f'http://127.0.0.1:{args.port}/{preview_path}'
            print(
                f'[{index}/{len(preview_items)}] checking {item["paper_id"]}',
                flush=True,
            )

            screenshot_path = None
            try:
                await cdp.call('Page.navigate', {'url': url})
                load_timeout = False
                try:
                    await cdp.wait_for_event('Page.loadEventFired', timeout=20.0)
                except TimeoutError:
                    load_timeout = True

                ready = False
                preview_errors = []
                for _ in range(40):
                    state = await cdp.call(
                        'Runtime.evaluate',
                        {
                            'expression': """
                                ({
                                    ready: window.__codexPreviewReady === true,
                                    errors: Array.isArray(window.__codexPreviewErrors)
                                        ? window.__codexPreviewErrors.slice(0, 20)
                                        : [],
                                })
                            """,
                            'returnByValue': True,
                        },
                    )
                    value = state['result'].get('value', {})
                    ready = value.get('ready') is True
                    preview_errors = value.get('errors', [])
                    if ready:
                        break
                    await asyncio.sleep(0.25)

                result = await cdp.call(
                    'Runtime.evaluate',
                    {
                        'expression': """
                            (() => {
                                const latexLeakPatterns = [
                                    /\\\\(?:mathbb|mathcal|mathrm|mathbf|mathsf|mathtt|text|begin|end|left|right|frac|sum|int|partial|alpha|beta|gamma|delta|sigma|theta|lambda|mu|nu|rho|phi|psi|omega|cdot|times|approx|neq|infty|leq|geq|dagger|ddagger|prime|ldots|cdots|perp|oplus|coloneqq)\\b/
                                ];
                                const leakedText = [];
                                const walker = document.createTreeWalker(
                                    document.body,
                                    NodeFilter.SHOW_TEXT,
                                    {
                                        acceptNode(node) {
                                            if (!node.textContent || !node.textContent.trim()) {
                                                return NodeFilter.FILTER_REJECT;
                                            }
                                            const parent = node.parentElement;
                                            if (!parent) {
                                                return NodeFilter.FILTER_REJECT;
                                            }
                                            if (parent.closest('pre, code, script, style, .katex, .katex-display')) {
                                                return NodeFilter.FILTER_REJECT;
                                            }
                                            return NodeFilter.FILTER_ACCEPT;
                                        }
                                    }
                                );
                                let node = walker.nextNode();
                                while (node) {
                                    const text = node.textContent.replace(/\\s+/g, ' ').trim();
                                    if (
                                        text
                                        && latexLeakPatterns.some((pattern) => pattern.test(text))
                                    ) {
                                        leakedText.push(text.slice(0, 240));
                                        if (leakedText.length >= 20) {
                                            break;
                                        }
                                    }
                                    node = walker.nextNode();
                                }
                                const katexErrors = [...document.querySelectorAll('.katex-error')]
                                    .map((node) => node.textContent.trim())
                                    .filter(Boolean);
                            const brokenImages = [...document.images]
                                .filter((img) => !img.complete || img.naturalWidth === 0)
                                .map((img) => img.currentSrc || img.src);
                            const remoteImages = [...document.images]
                                .map((img) => img.currentSrc || img.src)
                                .filter((src) => {
                                    try {
                                        const url = new URL(src, location.href);
                                        return /^https?:/i.test(url.protocol)
                                            && url.origin !== location.origin;
                                    } catch (_error) {
                                        return /^https?:/i.test(src);
                                    }
                                });
                                const rawText = document.body.innerText;
                                const rawMatches = rawText.match(
                                    /\\\\(?:mbox|hbox|vbox|newaliascnt|aliascntreset|cmsNoteHeader|tensordelimiter|Author|affiliation|pubdiscuss|published|cmsorcid|cmsAuthorMark|orcidlink|faExternalLink|ignorespaces)\\b/g
                                ) || [];
                                return {
                                    title: document.title,
                                    bodyPreview: rawText.slice(0, 240),
                                    katexErrorCount: katexErrors.length,
                                    katexErrors: katexErrors.slice(0, 10),
                                    brokenImages,
                                    remoteImages,
                                    rawMacroCount: rawMatches.length,
                                    rawMacroMatches: rawMatches.slice(0, 20),
                                    visibleLatexLeakCount: leakedText.length,
                                    visibleLatexLeaks: leakedText,
                                };
                            })()
                        """,
                        'returnByValue': True,
                    },
                )
                value = result['result']['value']
                value['loadTimeout'] = load_timeout
                value['previewReady'] = ready
                value['previewErrors'] = preview_errors

                failure = (
                    load_timeout
                    or not ready
                    or bool(preview_errors)
                    or value['katexErrorCount'] > 0
                    or bool(value['brokenImages'])
                    or bool(value['remoteImages'])
                    or value['rawMacroCount'] > 0
                    or value['visibleLatexLeakCount'] > 0
                )
            except Exception as exc:
                value = {
                    'title': item['paper_id'],
                    'bodyPreview': '',
                    'katexErrorCount': 0,
                    'katexErrors': [],
                    'brokenImages': [],
                    'remoteImages': [],
                    'rawMacroCount': 0,
                    'rawMacroMatches': [],
                    'visibleLatexLeakCount': 0,
                    'visibleLatexLeaks': [],
                    'loadTimeout': False,
                    'previewReady': False,
                    'previewErrors': [],
                    'exception': str(exc),
                }
                failure = True

            if failure:
                screenshot = await cdp.call(
                    'Page.captureScreenshot',
                    {'format': 'png', 'captureBeyondViewport': True},
                )
                screenshot_path = screenshot_dir / (
                    f"{Path(item['html_path']).stem}.png"
                )
                screenshot_path.write_bytes(base64.b64decode(screenshot['data']))

            checked = {
                **item,
                **value,
                'url': url,
                'failure': failure,
                'screenshot': (
                    str(screenshot_path.relative_to(repo_root))
                    if screenshot_path is not None
                    else None
                ),
            }
            results.append(checked)
            if failure:
                failures.append(checked)

    if target_id is not None:
        with urlopen(f'http://127.0.0.1:{args.cdp_port}/json/close/{target_id}') as response:
            response.read()

    summary = {
        'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'count': len(results),
        'failures': len(failures),
        'results': results,
    }
    output_path.write_text(json.dumps(summary, indent=2))
    return summary


async def async_main() -> None:
    args = parse_args()
    repo_root = Path(args.repo_root).resolve()
    ensure_port_available(args.port)
    server, thread = start_server(repo_root, args.port)
    try:
        summary = await check_previews(args)
        print(json.dumps({
            'checked': summary['count'],
            'failures': summary['failures'],
            'output': str(Path(args.output)),
        }))
    finally:
        server.shutdown()
        thread.join(timeout=2.0)


if __name__ == '__main__':
    asyncio.run(async_main())
