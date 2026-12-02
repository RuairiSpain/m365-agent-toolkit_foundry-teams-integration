"""Test agent + Fabric from a laptop, using your own `az login` identity. No Teams, no OBO."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from azure.ai.projects import AIProjectClient
from azure.identity import AzureCliCredential

from agent import FoundryAgent
from fabric import FabricSql

credential = AzureCliCredential()
project = AIProjectClient(endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"], credential=credential)
agent = FoundryAgent(
    project.get_openai_client(), os.environ["FOUNDRY_AGENT_NAME"],
    FabricSql(os.environ["FABRIC_SQL_SERVER"], os.environ["FABRIC_SQL_DATABASE"]),
)
conversation = agent.new_conversation()
while question := input("> ").strip():
    token = credential.get_token("https://database.windows.net/.default").token
    print(agent.ask(conversation, question, token))
