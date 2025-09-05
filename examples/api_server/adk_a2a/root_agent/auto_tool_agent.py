import asyncio
import json
import os
from typing import Any, Dict, List, Optional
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

class AutoToolAgent:
    """Auto Tool Agent that uses LLM to automatically parse Agent Cards and generate tools"""

    def __init__(self, api_key: str, sub_agents: List[Any]):
        print("🚀 Initializing Auto Tool Agent...")

        # Initialize Gemini client
        self.gemini_client = genai.Client(api_key=api_key)
        self.sub_agents = sub_agents
        self.agent_cards = {}
        self.gemini_tools = []
        self.a2a_clients = {}

        print("✅ Auto Tool Agent initialization completed!")

    async def initialize(self):
        """Initialize the agent by fetching all Agent Cards and creating tools"""
        print("🔄 Initializing Agent Cards and Tools...")

        # Fetch Agent Cards for all sub_agents
        for agent in self.sub_agents:
            if hasattr(agent, 'agent_card') and agent.agent_card:
                try:
                    print(f"📋 Fetching Agent Card for {agent.name}...")
                    card = await self._get_agent_card(agent.agent_card)
                    self.agent_cards[agent.name] = card
                    print(f"✅ Agent Card loaded: {card.name} with {len(card.skills)} skills")
                except Exception as e:
                    print(f"❌ Failed to load Agent Card for {agent.name}: {e}")

        # Create tools from all Agent Cards using LLM
        self.gemini_tools = await self._create_gemini_tools_with_llm()
        print(f"🔧 Created {len(self.gemini_tools)} tools from Agent Cards")

        # Create A2A clients for each agent
        for agent_name, card in self.agent_cards.items():
            self.a2a_clients[agent_name] = card

        print("✅ Auto Tool Agent initialization completed!")

    async def _get_agent_card(self, agent_card_url: str):
        """Fetch Agent Card from URL"""
        timeout = httpx.Timeout(60.0)

        async with httpx.AsyncClient(timeout=timeout) as httpx_client:
            resolver = A2ACardResolver(httpx_client=httpx_client, base_url=agent_card_url)
            return await resolver.get_agent_card()

    async def _create_gemini_tools_with_llm(self):
        """Use LLM to create Gemini tool definitions from Agent Cards"""
        tool_declarations = []

        for agent_name, card in self.agent_cards.items():
            print(f"🔧 Creating tools for {agent_name} using LLM...")

            for skill in card.skills:
                # Use LLM to parse skill and create function declaration
                tool_def = await self._parse_skill_with_llm(skill)
                if tool_def:
                    tool_declarations.append(tool_def)
                    print(f"  ✅ Created tool: {skill.id}")

        return [types.Tool(function_declarations=tool_declarations)] if tool_declarations else []

    async def _parse_skill_with_llm(self, skill):
        """Use LLM to parse skill and create function declaration"""
        # Prepare skill information for LLM
        skill_info = {
            "id": skill.id,
            "description": skill.description,
            "examples": skill.examples if hasattr(skill, 'examples') else [],
            "input_modes": skill.input_modes if hasattr(skill, 'input_modes') else [],
            "tags": skill.tags if hasattr(skill, 'tags') else []
        }

        # Create prompt for LLM to parse the skill
        prompt = f"""
You are an expert at parsing Agent Card skills and converting them to Gemini function declarations.

Given this skill information:
{json.dumps(skill_info, indent=2)}

Please analyze the skill and create a proper Gemini function declaration with:
1. Correct parameter types based on examples and description
2. Appropriate parameter descriptions
3. Required parameters based on the skill's purpose
4. Proper JSON schema format

Return ONLY a valid JSON object with this exact structure:
{{
    "name": "skill_id",
    "description": "skill_description",
    "parameters": {{
        "type": "object",
        "properties": {{
            "param_name": {{
                "type": "parameter_type",
                "description": "parameter_description"
            }}
        }},
        "required": ["required_param1", "required_param2"]
    }}
}}

Analyze the examples carefully to determine:
- What parameters are needed
- What types they should be (string, integer, boolean, etc.)
- Which parameters are required vs optional
- Appropriate descriptions for each parameter

Return only the JSON, no other text.
"""

        try:
            # Use LLM to parse the skill
            response = self.gemini_client.models.generate_content(
                model='gemini-2.0-flash',
                contents=[types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=prompt)]
                )],
                config=types.GenerateContentConfig(
                    temperature=0.1,  # Low temperature for consistent parsing
                    response_mime_type="application/json"
                )
            )

            # Parse LLM response
            if response.candidates and response.candidates[0].content.parts:
                tool_json = response.candidates[0].content.parts[0].text
                tool_data = json.loads(tool_json)

                # Create FunctionDeclaration from LLM output
                return types.FunctionDeclaration(
                    name=tool_data["name"],
                    description=tool_data["description"],
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties=tool_data["parameters"]["properties"],
                        required=tool_data["parameters"]["required"]
                    )
                )

        except Exception as e:
            print(f"  ⚠️ LLM parsing failed for {skill.id}: {e}")
            # Fallback to basic parsing
            return self._create_basic_function_declaration(skill)

        return None

    def _create_basic_function_declaration(self, skill):
        """Fallback basic function declaration if LLM parsing fails"""
        return types.FunctionDeclaration(
            name=skill.id,
            description=skill.description,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "input": {
                        "type": "string",
                        "description": "Input for the skill"
                    }
                },
                required=["input"]
            )
        )

    async def _call_skill(self, skill_id: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Call A2A skill using LLM to format the request"""
        timeout = httpx.Timeout(60.0)

        # Find which agent has this skill
        target_agent = None
        target_card = None

        for agent_name, card in self.agent_cards.items():
            if any(skill.id == skill_id for skill in card.skills):
                target_agent = agent_name
                target_card = card
                break

        if not target_card:
            return {'success': False, 'error': f'Skill {skill_id} not found in any agent'}

        # Use LLM to format the request properly
        formatted_request = await self._format_skill_request_with_llm(skill_id, args, target_card)

        async with httpx.AsyncClient(timeout=timeout) as httpx_client:
            try:
                # Create A2A client
                a2a_client = A2AClient(httpx_client=httpx_client, agent_card=target_card)

                # Use LLM-formatted request
                message_payload = {
                    'message': {
                        'role': 'user',
                        'parts': [{'kind': 'data', 'data': formatted_request}],
                        'messageId': uuid4().hex,
                    },
                    'configuration': MessageSendConfiguration(blocking=True, history_length=10)
                }

                request = SendMessageRequest(
                    id=str(uuid4()),
                    params=MessageSendParams(**message_payload)
                )

                response = await a2a_client.send_message(request)

                # Use LLM to parse response
                return await self._parse_skill_response_with_llm(response, skill_id)

            except Exception as e:
                return {'success': False, 'error': str(e)}

    async def _format_skill_request_with_llm(self, skill_id: str, args: Dict[str, Any], target_card) -> Dict[str, Any]:
        """Use LLM to format skill request based on Agent Card examples"""
        # Find the skill in the card
        skill = None
        for s in target_card.skills:
            if s.id == skill_id:
                skill = s
                break

        if not skill:
            return {'method': skill_id, 'params': args}

        # Create prompt for LLM to format the request
        prompt = f"""
You are an expert at formatting requests for A2A skills based on Agent Card examples.

Given this skill information:
- Skill ID: {skill_id}
- Description: {skill.description}
- Examples: {json.dumps(skill.examples, indent=2) if hasattr(skill, 'examples') else '[]'}
- Input modes: {skill.input_modes if hasattr(skill, 'input_modes') else '[]'}

And these user-provided arguments:
{json.dumps(args, indent=2)}

Please format the request according to the skill's expected format based on the examples.
Return ONLY a valid JSON object that matches the expected format from the examples.

The response should be in this format:
{{
    "method": "skill_id",
    "params": {{
        "param1": "value1",
        "param2": "value2"
    }}
}}

Analyze the examples to understand:
1. The exact parameter names expected
2. The data types for each parameter
3. Any required vs optional parameters
4. The correct structure

Return only the JSON, no other text.
"""

        try:
            response = self.gemini_client.models.generate_content(
                model='gemini-2.0-flash',
                contents=[types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=prompt)]
                )],
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    response_mime_type="application/json"
                )
            )

            if response.candidates and response.candidates[0].content.parts:
                formatted_json = response.candidates[0].content.parts[0].text
                return json.loads(formatted_json)

        except Exception as e:
            print(f"  ⚠️ LLM request formatting failed for {skill_id}: {e}")

        # Fallback to basic formatting
        return {'method': skill_id, 'params': args}

    async def _parse_skill_response_with_llm(self, response, skill_id: str) -> Dict[str, Any]:
        """Use LLM to parse skill response and extract meaningful data"""
        # Extract raw response data
        raw_data = None
        if hasattr(response, 'result') and response.result:
            if hasattr(response.result, 'message') and response.result.message:
                raw_data = response.result.message.parts[0].data if response.result.message.parts else None
            else:
                raw_data = response.result
        elif hasattr(response, 'message') and response.message:
            raw_data = response.message.parts[0].data if response.message.parts else None
        else:
            raw_data = response

        if not raw_data:
            return {'success': False, 'error': 'No response data received'}

        # Use LLM to parse and structure the response
        prompt = f"""
You are an expert at parsing and structuring A2A skill responses.

Given this raw response data from skill '{skill_id}':
{json.dumps(raw_data, indent=2) if isinstance(raw_data, (dict, list)) else str(raw_data)}

Please analyze and structure this response into a clean, useful format.
Return ONLY a valid JSON object with this structure:
{{
    "success": true/false,
    "data": {{
        // structured response data
    }},
    "error": "error message if any"
}}

Guidelines:
1. If the response contains useful data, set success: true and structure the data appropriately
2. If the response indicates an error, set success: false and include the error message
3. Extract the most relevant information from the raw response
4. Structure arrays and objects in a logical way
5. Preserve important metadata if present

Return only the JSON, no other text.
"""

        try:
            llm_response = self.gemini_client.models.generate_content(
                model='gemini-2.0-flash',
                contents=[types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=prompt)]
                )],
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    response_mime_type="application/json"
                )
            )

            if llm_response.candidates and llm_response.candidates[0].content.parts:
                parsed_json = llm_response.candidates[0].content.parts[0].text
                return json.loads(parsed_json)

        except Exception as e:
            print(f"  ⚠️ LLM response parsing failed for {skill_id}: {e}")

        # Fallback to basic parsing
        return {
            'success': True,
            'data': raw_data
        }

    def _generate_response(self, user_input: str) -> str:
        """Generate response using Gemini with tools"""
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

    def _check_function_call(self, user_input: str) -> Optional[types.FunctionCall]:
        """Check if there's a function call using LLM"""
        config = types.GenerateContentConfig(
            temperature=0.3,  # Lower temperature for more consistent function calling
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
        """Process user message with LLM-enhanced response generation"""
        # Check if skill call is needed
        function_call = self._check_function_call(user_input)

        if function_call:
            print(f"🔧 [Skill Execution] {function_call.name}: {function_call.args}")

            # Call skill
            skill_result = await self._call_skill(function_call.name, dict(function_call.args))

            if skill_result['success']:
                # Use LLM to generate intelligent response based on results
                return await self._generate_intelligent_response(user_input, skill_result)
            else:
                return f"❌ Skill execution failed: {skill_result['error']}"
        else:
            # Generate response directly
            return self._generate_response(user_input)

    async def _generate_intelligent_response(self, user_input: str, skill_result: Dict[str, Any]) -> str:
        """Use LLM to generate intelligent response based on skill results"""
        result_data = skill_result['data']

        # Create a comprehensive prompt for LLM to generate response
        prompt = f"""
You are an intelligent assistant that helps users understand and interact with data from various skills.

User's original question: {user_input}

Skill execution results:
{json.dumps(result_data, ensure_ascii=False, indent=2) if isinstance(result_data, (dict, list)) else str(result_data)}

Please provide a helpful, informative response that:
1. Directly answers the user's question using the skill results
2. Summarizes the key findings in a clear, readable format
3. Highlights the most important information
4. If the results contain a list of items (like papers), provide a brief summary of the main items
5. If the results contain metadata, explain what it means
6. If the results contain search results, organize them in a useful way
7. Use appropriate formatting and structure for readability

Guidelines:
- Be concise but informative
- Focus on what the user actually asked for
- If there are multiple results, prioritize the most relevant ones
- Use bullet points or numbered lists when appropriate
- Explain any technical terms in simple language
- If the results are empty or indicate no matches, explain this clearly

Provide a well-structured response that directly addresses the user's question.
"""

        try:
            response = self.gemini_client.models.generate_content(
                model='gemini-2.0-flash',
                contents=[types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=prompt)]
                )],
                config=types.GenerateContentConfig(
                    temperature=0.7,
                    max_output_tokens=2048
                )
            )

            if response.candidates and response.candidates[0].content.parts:
                return response.candidates[0].content.parts[0].text

        except Exception as e:
            print(f"  ⚠️ LLM response generation failed: {e}")

        # Fallback to basic response
        if isinstance(result_data, dict):
            result_text = json.dumps(result_data, ensure_ascii=False, indent=2)
        else:
            result_text = str(result_data)

        return f"Here are the results for your query '{user_input}':\n\n{result_text}"

    async def start_conversation(self):
        """Start conversation"""
        try:
            # Initialize the agent
            await self.initialize()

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
