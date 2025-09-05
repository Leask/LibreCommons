from google.adk.agents.remote_a2a_agent import AGENT_CARD_WELL_KNOWN_PATH
from google.adk.agents.remote_a2a_agent import RemoteA2aAgent
from google.adk.a2a.utils.agent_to_a2a import to_a2a
from google.adk.agents.agent import Agent

# root_agent = RemoteA2aAgent(
#     name="Arxiv_Remote_Agent",
#     description=(
#         "Helpful assistant that can query arxiv papers, get arxiv paper metadata, and get arxiv paper markdown."
#     ),
#     agent_card=f"https://arxiv-a2a.kalos.art/{AGENT_CARD_WELL_KNOWN_PATH}",
# )

root_agent = Agent(
    name="Arxiv_Agent",
    model='gemini-2.5-flash',
    description=(
        "Helpful assistant that can query arxiv papers, get arxiv paper metadata, and get arxiv paper markdown."
    ),
    # sub_agents=[remote_root_agent],
)

a2a_app = to_a2a(root_agent, port=8001)
