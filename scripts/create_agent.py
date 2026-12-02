"""Create a new version of the Foundry prompt agent. Run with `az login` as a Foundry project user."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import FunctionTool, PromptAgentDefinition
from azure.identity import AzureCliCredential

from agent import INSTRUCTIONS, TOOLS


def definition(model: str) -> PromptAgentDefinition:
    return PromptAgentDefinition(
        model=model, instructions=INSTRUCTIONS,
        tools=[FunctionTool(strict=True, **t) for t in TOOLS],
    )


if __name__ == "__main__":
    project = AIProjectClient(endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"], credential=AzureCliCredential())
    agent = project.agents.create_version(
        agent_name=os.environ["FOUNDRY_AGENT_NAME"], definition=definition(os.environ["FOUNDRY_MODEL"])
    )
    print(f"Created {agent.name} version {agent.version}")
