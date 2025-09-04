import asyncio
import json
import os
from typing import Any, Dict
from uuid import uuid4

import httpx
from google import genai
from google.genai import types
from dotenv import load_dotenv

from a2a.client import A2ACardResolver, A2AClient
from a2a.types import (
    MessageSendParams,
    SendMessageRequest,
    MessageSendConfiguration,
)

# Load environment variables
load_dotenv()

# Configuration
GOOGLE_API_KEY = os.getenv("GEMINI_API_KEY")
AGENT_URL = "https://arxiv-a2a.kalos.art/"

class A2AGeminiAgent:
    """Intelligent Agent using A2A SDK and Gemini"""

    def __init__(self, api_key: str, agent_url: str):
        print("🚀 Initializing A2A Gemini Agent...")

        # Initialize Gemini client
        self.gemini_client = genai.Client(api_key=api_key)
        self.agent_url = agent_url
        self.agent_card = None
        self.gemini_tools = None

        print("✅ Agent initialization completed!")

    async def _get_agent_card(self):
        """Fetch Agent Card"""
        timeout = httpx.Timeout(60.0)

        async with httpx.AsyncClient(timeout=timeout) as httpx_client:
            resolver = A2ACardResolver(httpx_client=httpx_client, base_url=self.agent_url)
            return await resolver.get_agent_card()

    def _create_gemini_tools(self):
        """Create Gemini tool definitions"""
        tool_declarations = []

        for skill in self.agent_card.skills:
            # Simplified parameter definitions
            parameters = {
                'topic': {'type': 'string', 'description': 'Search topic'},
                'max_results': {'type': 'string', 'description': 'Maximum number of results'},
                'paper_id': {'type': 'string', 'description': 'Paper ID'},
                'paper_hash': {'type': 'string', 'description': 'Paper hash value'}
            }

            func = types.FunctionDeclaration(
                name=skill.id,
                description=skill.description,
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties=parameters,
                    required=['topic'] if 'query' in skill.id else ['paper_id'] if 'meta' in skill.id else ['paper_hash']
                )
            )
            tool_declarations.append(func)

        return [types.Tool(function_declarations=tool_declarations)] if tool_declarations else []

    async def _call_skill(self, skill_id: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Call A2A skill - within proper httpx context"""
        timeout = httpx.Timeout(60.0)

        async with httpx.AsyncClient(timeout=timeout) as httpx_client:
            try:
                # Create A2A client within httpx context
                a2a_client = A2AClient(httpx_client=httpx_client, agent_card=self.agent_card)

                message_payload = {
                    'message': {
                        'role': 'user',
                        'parts': [{'kind': 'data', 'data': {'skill_id': skill_id, **args}}],
                        'messageId': uuid4().hex,
                    },
                    'configuration': MessageSendConfiguration(blocking=True, history_length=10)
                }

                request = SendMessageRequest(
                    id=str(uuid4()),
                    params=MessageSendParams(**message_payload)
                )

                response = await a2a_client.send_message(request)

                # Check response structure
                if hasattr(response, 'result') and response.result:
                    if hasattr(response.result, 'message') and response.result.message:
                        return {
                            'success': True,
                            'data': response.result.message.parts[0].data if response.result.message.parts else None
                        }
                    else:
                        return {
                            'success': True,
                            'data': response.result
                        }
                elif hasattr(response, 'message') and response.message:
                    return {
                        'success': True,
                        'data': response.message.parts[0].data if response.message.parts else None
                    }
                else:
                    return {
                        'success': True,
                        'data': response
                    }

            except Exception as e:
                return {'success': False, 'error': str(e)}

    def _generate_response(self, user_input: str) -> str:
        """Generate response using Gemini"""
        config = types.GenerateContentConfig(
            temperature=0.7,
            tools=self.gemini_tools
        )

        contents = [
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=user_input)],
            )
        ]

        response_text = ""
        for chunk in self.gemini_client.models.generate_content_stream(
            model='gemini-2.0-flash',
            contents=contents,
            config=config,
        ):
            response_text += chunk.text or ""

        return response_text

    def _check_function_call(self, user_input: str) -> types.FunctionCall:
        """Check if there's a function call"""
        config = types.GenerateContentConfig(
            temperature=0.7,
            tools=self.gemini_tools
        )

        contents = [
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=user_input)],
            )
        ]

        try:
            response = self.gemini_client.models.generate_content(
                model='gemini-2.0-flash',
                contents=contents,
                config=config,
            )

            if (response.candidates and
                response.candidates[0].content.parts and
                hasattr(response.candidates[0].content.parts[0], 'function_call')):

                function_call = response.candidates[0].content.parts[0].function_call
                if function_call and function_call.name:
                    return function_call
        except Exception:
            pass
        return None

    async def process_message(self, user_input: str) -> str:
        """Process user message"""
        # Check if skill call is needed
        function_call = self._check_function_call(user_input)

        if function_call:
            print(f"🔧 [Skill Execution] {function_call.name}: {function_call.args}")

            # Call skill
            skill_result = await self._call_skill(function_call.name, dict(function_call.args))

            if skill_result['success']:
                # Generate response based on results
                result_data = skill_result['data']
                if isinstance(result_data, dict):
                    result_text = json.dumps(result_data, ensure_ascii=False, indent=2)
                else:
                    result_text = str(result_data)

                # Use Gemini to generate final response
                final_prompt = f"""
                User asked: {user_input}

                Skill execution results:
                {result_text}

                Please answer the user's question based on the above results. If the results are a paper list, please briefly summarize the main papers.
                """

                return self._generate_response(final_prompt)
            else:
                return f"❌ Skill execution failed: {skill_result['error']}"
        else:
            # Generate response directly
            return self._generate_response(user_input)

    async def start_conversation(self):
        """Start conversation"""
        try:
            # Fetch Agent Card
            self.agent_card = await self._get_agent_card()
            print(f"📋 Agent: {self.agent_card.name}")
            print(f"🔧 Available skills: {len(self.agent_card.skills)}")

            # Create Gemini tools
            self.gemini_tools = self._create_gemini_tools()

            print("✅ A2A Agent initialization completed!")
            print("\n💬 Conversation started! Type 'exit' to quit.")

            while True:
                try:
                    user_input = input("\nYou: ").strip()
                    if user_input.lower() in ['exit', 'quit']:
                        print("👋 Goodbye!")
                        break

                    if not user_input:
                        continue

                    response = await self.process_message(user_input)
                    print(f"\n🤖 Agent: {response}")

                except KeyboardInterrupt:
                    print("\n👋 Goodbye!")
                    break
                except EOFError:
                    print("\n👋 Input ended, goodbye!")
                    break
                except Exception as e:
                    print(f"❌ Error processing message: {e}")
                    break

        except Exception as e:
            print(f"❌ Initialization failed: {e}")

async def main():
    """Main program"""
    if not GOOGLE_API_KEY:
        print("❌ Error: Please set GEMINI_API_KEY environment variable")
        print("💡 Tips:")
        print("   1. Create .env file in project root directory")
        print("   2. Add GEMINI_API_KEY=your_api_key_here")
        print("   3. Or use export GEMINI_API_KEY=your_api_key_here")
        return

    agent = A2AGeminiAgent(GOOGLE_API_KEY, AGENT_URL)
    await agent.start_conversation()

if __name__ == "__main__":
    asyncio.run(main())
