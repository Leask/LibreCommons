
from google.adk.agents.remote_a2a_agent import AGENT_CARD_WELL_KNOWN_PATH
from google.adk.agents.remote_a2a_agent import RemoteA2aAgent
from google.adk.agents.llm_agent import Agent
from google.adk.tools.agent_tool import AgentTool


remote_a2a_agent = RemoteA2aAgent(
    name="Arxiv_Remote_Root_Agent",
    description=(
        f"Helpful assistant that can query arxiv papers, get arxiv paper metadata, and get arxiv paper markdown. Please use the following agent card: https://arxiv-a2a.kalos.art this a2a service DOES NOT support chat mode. PLEASE follow the examples and input format in the examples parameter in the agent card. DATA must submit in JSON format. besure to submit with method and params in data."
    ),
    # agent_card=f"https://arxiv-a2a.kalos.art{AGENT_CARD_WELL_KNOWN_PATH}",
    agent_card=f"http://192.168.1.204:8001/{AGENT_CARD_WELL_KNOWN_PATH}",
)

root_agent = Agent(
    name="root_agent",
    model='gemini-2.5-flash',
    instruction=(
        "You are a helpful assistant that can query arxiv papers, get arxiv paper metadata, and get arxiv paper markdown."
    ),
    tools=[AgentTool(remote_a2a_agent)],
)
