import logging
import httpx

from a2a.client import A2ACardResolver, ClientFactory
from a2a.client.client import ClientConfig
from a2a.types import AgentCard, Message
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from uuid import uuid4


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
        factory = ClientFactory(ClientConfig(httpx_client=httpx_client))
        client = factory.create(final_agent_card_to_use)
        logger.info('Client initialized via ClientFactory (JSON-RPC).')

        message = Message(
            role='user',
            parts=[{'kind': 'text', 'text': 'What is the latest paper on CUDA?'}],
            messageId=uuid4().hex,
        )

        try:
            print("Streaming request response:")
            async for chunk in client.send_message(message):
                if hasattr(chunk, 'model_dump'):
                    print(chunk.model_dump(mode='json', exclude_none=True))
                else:
                    print(chunk)
        except Exception as e:
            logger.error(f"Streaming request failed: {e}")
        # --8<-- [end:send_message]


if __name__ == '__main__':
    import asyncio

    asyncio.run(main())
