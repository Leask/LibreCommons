from __future__ import annotations
import logging
import os
import time
from http.cookiejar import MozillaCookieJar
from pathlib import Path

import httpx

from a2a.client import A2ACardResolver, ClientFactory
from a2a.client.client import ClientConfig
from a2a.types import (
    AgentCard,
    Message,
    MessageSendConfiguration,
    MessageSendParams,
    TaskStatusUpdateEvent,
)
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from uuid import uuid4


def extract_text_from_message(chunk: Message) -> str:
    """Extract text content from a Message object."""
    text_content = ""
    if hasattr(chunk, 'parts') and chunk.parts:
        for part in chunk.parts:
            if hasattr(part, 'text') and part.text:
                text_content += part.text
            elif hasattr(part, 'root') and hasattr(part.root, 'text'):
                text_content += part.root.text
    elif hasattr(chunk, 'content'):
        text_content = chunk.content
    elif hasattr(chunk, 'text'):
        text_content = chunk.text
    return text_content


async def main() -> None:
    # Configure logging to show INFO level messages
    logging.basicConfig(level=logging.INFO)
    logger = logging.getLogger(__name__)  # Get a logger instance

    # Configuration options - will be auto-detected from server capabilities

    # --8<-- [start:A2ACardResolver]

    base_url = os.getenv('A2A_TEST_BASE_URL', 'http://localhost/a2a/')
    token = os.getenv('A2A_TEST_BEARER_TOKEN')
    gemini_api_key = os.getenv('GEMINI_API_KEY')

    # timeout for 5 minutes
    timeout = httpx.Timeout(300.0)

    default_headers = None
    if token:
        default_headers = {'Authorization': f'Bearer {token}'}
    if gemini_api_key:
        if default_headers is None:
            default_headers = {}
        default_headers['GEMINI_API_KEY'] = f'{gemini_api_key}'

    guest_cookie_path: Path | None = None
    guest_cookie_jar: MozillaCookieJar | None = None
    if not token and not gemini_api_key:
        env_path = os.getenv('A2A_TEST_GUEST_COOKIE_JAR')
        guest_cookie_path = Path(env_path) if env_path else Path.cwd() / 'a2a_guest.cookies'
        guest_cookie_jar = MozillaCookieJar(str(guest_cookie_path))
        if guest_cookie_path.exists():
            try:
                guest_cookie_jar.load(ignore_discard=True, ignore_expires=True)
                logger.info(f'Loaded guest session cookies from {guest_cookie_path}')
            except (OSError, ValueError) as exc:
                logger.warning(f'Failed to load guest cookie jar {guest_cookie_path}: {exc}')
                guest_cookie_jar.clear()
        else:
            logger.info(f'Guest session mode enabled; new cookie jar will be created at {guest_cookie_path}')
        logger.info('Running A2A test client with guest session cookies')
    else:
        logger.info('Using header-based authentication for A2A test client')

    print(default_headers)
    async with httpx.AsyncClient(timeout=timeout, headers=default_headers, cookies=guest_cookie_jar) as httpx_client:
        # Initialize A2ACardResolver
        resolver = A2ACardResolver(
            httpx_client=httpx_client,
            base_url=base_url,
        )
        # --8<-- [end:A2ACardResolver]

        # Fetch Public Agent Card and Initialize Client
        final_agent_card_to_use: AgentCard | None = None

        try:
            logger.info(
                f'Attempting to fetch public agent card from: {base_url}{AGENT_CARD_WELL_KNOWN_PATH}'
            )
            _public_card = (
                await resolver.get_agent_card()
            )  # Fetches from default public path
            logger.info('Successfully fetched public agent card:')
            logger.info(
                _public_card.model_dump_json(indent=2, exclude_none=True)
            )
            final_agent_card_to_use = _public_card
            logger.info(
                '\nUsing PUBLIC agent card for client initialization (default).'
            )

            if (
                _public_card
            ):  # supports_authenticated_extended_card is False or None
                logger.info(
                    '\nPublic card does not indicate support for an extended card. Using public card.'
                )

        except Exception as e:
            logger.error(
                f'Critical error fetching public agent card: {e}', exc_info=True
            )
            raise RuntimeError(
                'Failed to fetch the public agent card. Cannot continue.'
            ) from e

        # --8<-- [start:send_message]
        # Auto-detect streaming capability from server
        server_supports_streaming = final_agent_card_to_use.capabilities.streaming

        # Configure client with auto-detected capabilities
        client_config = ClientConfig(
            httpx_client=httpx_client,
            streaming=server_supports_streaming,
            polling=not server_supports_streaming,
            accepted_output_modes=['text/plain', 'application/json', 'text/markdown']
        )

        factory = ClientFactory(client_config)
        client = factory.create(final_agent_card_to_use)

        mode_text = "streaming" if server_supports_streaming else "non-streaming"
        logger.info(f'Client initialized via ClientFactory (JSON-RPC) in {mode_text} mode.')
        logger.info(f'Server capabilities: streaming={server_supports_streaming}')

        # Use a stable session id for this test run (persist in real apps)
        stable_session_id = str(uuid4())
        print(f"Using context_id for session: {stable_session_id}")

        message = Message(
            role='user',
            parts=[{'kind': 'text', 'text': 'papers related to healthcare'}],
            message_id=str(uuid4()),
            context_id=stable_session_id,
        )

        try:
            if server_supports_streaming:
                print("🚀 Starting streaming request...")
            else:
                print("📤 Starting non-streaming request...")
            print("=" * 60)

            start_time = time.time()
            chunk_count = 0
            message_parts = []

            # 根据服务器能力自动选择方法
            if server_supports_streaming:
                config = MessageSendConfiguration(
                    accepted_output_modes=client_config.accepted_output_modes,
                    blocking=False,  # 明确设置为 False 表示 streaming
                )
                params = MessageSendParams(message=message, configuration=config)

                try:
                    stream_generator = client._transport.send_message_streaming(params, context=None)
                    async for chunk in stream_generator:
                        chunk_count += 1

                        # 处理 Message 或任务状态事件
                        if isinstance(chunk, Message):
                            text_content = extract_text_from_message(chunk)
                            if text_content:
                                message_parts.append(text_content)
                        elif isinstance(chunk, TaskStatusUpdateEvent):
                            if chunk.status and chunk.status.message:
                                text_content = extract_text_from_message(
                                    chunk.status.message
                                )
                                if text_content:
                                    message_parts.append(text_content)

                except Exception as e:
                    logger.error(f"❌ Request failed: {e}")
                    logger.error(f"Error type: {type(e).__name__}")
                    return
            else:
                # 非 streaming 模式，使用普通的 send_message
                async for chunk in client.send_message(message):
                    chunk_count += 1

                    # 处理 Message 或任务状态事件
                    if isinstance(chunk, Message):
                        text_content = extract_text_from_message(chunk)
                        if text_content:
                            message_parts.append(text_content)
                    elif isinstance(chunk, TaskStatusUpdateEvent):
                        if chunk.status and chunk.status.message:
                            text_content = extract_text_from_message(
                                chunk.status.message
                            )
                            if text_content:
                                message_parts.append(text_content)

            end_time = time.time()
            duration = end_time - start_time

            print("\n" + "=" * 60)
            mode_text = "streaming" if server_supports_streaming else "non-streaming"
            print(f"✅ {mode_text.title()} request completed!")
            print(f"📊 Statistics:")
            print(f"   Total chunks received: {chunk_count}")
            print(f"   Duration: {duration:.2f} seconds")
            if duration > 0:
                print(f"   Average chunks per second: {chunk_count/duration:.2f}")

            if message_parts:
                full_message = "".join(message_parts)
                print(f"   Total message length: {len(full_message)} characters")
                print(f"   Full response:")
                print(f"   {full_message}")

        except Exception as e:
            logger.error(f"❌ Request failed: {e}")
            logger.error(f"Error type: {type(e).__name__}")
        finally:
            if guest_cookie_jar is not None and guest_cookie_path is not None:
                guest_cookie_jar.clear()
                for cookie in httpx_client.cookies.jar:
                    guest_cookie_jar.set_cookie(cookie)
                try:
                    guest_cookie_jar.save(ignore_discard=True, ignore_expires=True)
                    logger.info(f'Saved guest session cookies to {guest_cookie_path}')
                except OSError as exc:
                    logger.warning(f'Failed to persist guest cookie jar {guest_cookie_path}: {exc}')
        # --8<-- [end:send_message]


if __name__ == '__main__':
    import asyncio

    asyncio.run(main())
