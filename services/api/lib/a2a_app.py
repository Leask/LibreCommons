from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Any

from a2a.extensions.common import HTTP_EXTENSION_HEADER
from a2a.server.apps import A2AStarletteApplication
from a2a.server.context import ServerCallContext
from a2a.types import JSONRPCErrorResponse, JSONRPCResponse
from a2a.types import SendStreamingMessageResponse
from sse_starlette.event import ServerSentEvent
from sse_starlette.sse import EventSourceResponse
from starlette.responses import JSONResponse, Response

_DEFAULT_SSE_PING_INTERVAL_SECONDS = 15

def _resolve_sse_ping_interval_seconds() -> int:
    raw_value = os.getenv('A2A_SSE_PING_INTERVAL_SECONDS')
    if raw_value is None or raw_value == '':
        return _DEFAULT_SSE_PING_INTERVAL_SECONDS

    try:
        parsed = int(raw_value)
    except ValueError:
        print(
            'Invalid A2A_SSE_PING_INTERVAL_SECONDS value '
            f'{raw_value!r}; falling back to '
            f'{_DEFAULT_SSE_PING_INTERVAL_SECONDS}s.',
            flush=True,
        )
        return _DEFAULT_SSE_PING_INTERVAL_SECONDS

    if parsed <= 0:
        print(
            'A2A_SSE_PING_INTERVAL_SECONDS must be positive; '
            f'got {parsed}. Falling back to '
            f'{_DEFAULT_SSE_PING_INTERVAL_SECONDS}s.',
            flush=True,
        )
        return _DEFAULT_SSE_PING_INTERVAL_SECONDS

    return parsed


def _build_ping_message() -> ServerSentEvent:
    timestamp = datetime.now(timezone.utc).isoformat()
    return ServerSentEvent(comment=f'a2a-ping {timestamp}')


class ConfigurableA2AStarletteApplication(A2AStarletteApplication):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._sse_ping_interval_seconds = _resolve_sse_ping_interval_seconds()

    @property
    def sse_ping_interval_seconds(self) -> int:
        return self._sse_ping_interval_seconds

    def _create_response(
        self,
        context: ServerCallContext,
        handler_result: (
            AsyncGenerator[SendStreamingMessageResponse]
            | JSONRPCErrorResponse
            | JSONRPCResponse
        ),
    ) -> Response:
        headers = {}
        if exts := context.activated_extensions:
            headers[HTTP_EXTENSION_HEADER] = ', '.join(sorted(exts))

        if isinstance(handler_result, AsyncGenerator):
            async def event_generator(
                stream: AsyncGenerator[SendStreamingMessageResponse],
            ) -> AsyncGenerator[dict[str, str]]:
                async for item in stream:
                    yield {
                        'data': item.root.model_dump_json(
                            exclude_none=True,
                        )
                    }

            return EventSourceResponse(
                event_generator(handler_result),
                headers=headers,
                ping=self._sse_ping_interval_seconds,
                ping_message_factory=_build_ping_message,
            )

        if isinstance(handler_result, JSONRPCErrorResponse):
            return JSONResponse(
                handler_result.model_dump(
                    mode='json',
                    exclude_none=True,
                ),
                headers=headers,
            )

        return JSONResponse(
            handler_result.root.model_dump(mode='json', exclude_none=True),
            headers=headers,
        )


__all__ = [
    'ConfigurableA2AStarletteApplication',
    '_build_ping_message',
    '_resolve_sse_ping_interval_seconds',
]
