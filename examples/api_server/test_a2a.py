import logging
import json
from typing import Any
from uuid import uuid4

import httpx

from a2a.client import A2ACardResolver, A2AClient
from a2a.types import (
    AgentCard,
    MessageSendParams,
    SendMessageRequest,
    SendStreamingMessageRequest,
    MessageSendConfiguration,
)
from a2a.utils.constants import (
    AGENT_CARD_WELL_KNOWN_PATH,
    EXTENDED_AGENT_CARD_PATH,
)


async def main() -> None:
    # Configure logging to show INFO level messages
    logging.basicConfig(level=logging.INFO)
    logger = logging.getLogger(__name__)  # Get a logger instance

    # --8<-- [start:A2ACardResolver]

    base_url = 'http://localhost:8083'
    # base_url = 'https://arxiv-a2a.kalos.art/'

    # timeout for 5 minutes
    timeout = httpx.Timeout(300.0)

    async with httpx.AsyncClient(timeout=timeout) as httpx_client:
        # Initialize A2ACardResolver
        resolver = A2ACardResolver(
            httpx_client=httpx_client,
            base_url=base_url,
            # agent_card_path uses default, extended_agent_card_path also uses default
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
        client = A2AClient(
            httpx_client=httpx_client, agent_card=final_agent_card_to_use
        )
        logger.info('A2AClient initialized.')

        # Example 1: Query arxiv papers
        send_message_payload: dict[str, Any] = {
            'message': {
                'role': 'user',
                'parts': [
                    {'kind': 'data', 'data': {
                        'method': 'query_arxiv_papers',
                        'params': {
                            'topic': 'CUDA',
                            'max_results': 5
                        }
                    }}
                ],
                'messageId': uuid4().hex,
            },
            'configuration': MessageSendConfiguration(
                blocking=False,  # Non-blocking mode, avoid timeout
                history_length=10
            )
        }

        # Method 1: Non-blocking request for query_arxiv_papers
        try:
            request = SendMessageRequest(
                id=str(uuid4()), params=MessageSendParams(**send_message_payload)
            )
            response = await client.send_message(request)
            print("Standard request response (query_arxiv_papers):")
            print(response.model_dump(mode='json', exclude_none=True))
        except Exception as e:
            logger.error(f"Standard request failed: {e}")

        # Method 2: Streaming
        try:
            streaming_request = SendStreamingMessageRequest(
                id=str(uuid4()), params=MessageSendParams(**send_message_payload)
            )

            stream_response = client.send_message_streaming(streaming_request)

            print("Streaming request response:")
            async for chunk in stream_response:
                print(chunk.model_dump(mode='json', exclude_none=True))
        except Exception as e:
            logger.error(f"Streaming request failed: {e}")

        # Example 2: Get arxiv paper metadata
        send_message_payload_meta: dict[str, Any] = {
            'message': {
                'role': 'user',
                'parts': [
                    {'kind': 'data', 'data': {
                        'method': 'get_arxiv_paper_meta',
                        'params': {
                            'paper_id': '2506.08330'
                        }
                    }}
                ],
                'messageId': uuid4().hex,
            },
            'configuration': MessageSendConfiguration(
                blocking=False,
                history_length=10
            )
        }

        try:
            request = SendMessageRequest(
                id=str(uuid4()), params=MessageSendParams(**send_message_payload_meta)
            )
            response = await client.send_message(request)
            print("Standard request response (get_arxiv_paper_meta):")
            print(response.model_dump(mode='json', exclude_none=True))
        except Exception as e:
            logger.error(f"Meta request failed: {e}")

        # Example 3: Get arxiv paper markdown
        send_message_payload_md: dict[str, Any] = {
            'message': {
                'role': 'user',
                'parts': [
                    {'kind': 'data', 'data': {
                        'method': 'get_arxiv_paper_markdown',
                        'params': {
                            'paper_hash': '185f022944fc25ab17d540493da2fb9c1105592a35eb5503e79959a5fa80a09d'
                        }
                    }}
                ],
                'messageId': uuid4().hex,
            },
            'configuration': MessageSendConfiguration(
                blocking=False,
                history_length=10
            )
        }

        try:
            request = SendMessageRequest(
                id=str(uuid4()), params=MessageSendParams(**send_message_payload_md)
            )
            response = await client.send_message(request)
            print("Standard request response (get_arxiv_paper_markdown):")
            print(response.model_dump(mode='json', exclude_none=True))
        except Exception as e:
            logger.error(f"Markdown request failed: {e}")

        # Example 4: Chat with arxiv agent
        send_message_payload_chat: dict[str, Any] = {
            'message': {
                'role': 'user',
                'parts': [
                    {'kind': 'text', 'text': 'What is the latest paper on CUDA?'}
                ],
                'messageId': uuid4().hex,
            },
            'configuration': MessageSendConfiguration(
                blocking=False,
                history_length=10
            )
        }

        try:
            request = SendMessageRequest(
                id=str(uuid4()), params=MessageSendParams(**send_message_payload_chat)
            )
            response = await client.send_message(request)
            print("Standard request response (chat_with_arxiv_agent):")
            print(response.model_dump(mode='json', exclude_none=True))
        except Exception as e:
            logger.error(f"Chat request failed: {e}")

        # --8<-- [end:send_message]


if __name__ == '__main__':
    import asyncio

    asyncio.run(main())
