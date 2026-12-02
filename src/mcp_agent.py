"""Call a Foundry agent as the signed-in user, for the three MCP authentication experiments."""
from dataclasses import dataclass

from openai import OpenAI

MODES = ("direct", "oauth", "userentra", "agentobo")
FOUNDRY_SCOPE = "https://ai.azure.com/.default"


@dataclass
class Reply:
    text: str
    response_id: str | None


def read_reply(response) -> Reply:
    links = [getattr(i, "consent_link", None) for i in response.output if i.type == "oauth_consent_request"]
    links = [link for link in links if link and link.startswith("https://")]
    if links:
        lines = "\n\n".join(f"[Authorise Fabric access]({link})" for link in links)
        return Reply(f"{lines}\n\nAfter authorising, send your question again.", response.id)
    if any(i.type == "mcp_approval_request" for i in response.output):
        return Reply("The agent asked for tool approval, which this MVP does not support.", None)
    return Reply(response.output_text or "No answer returned.", response.id)


class McpAgents:
    def __init__(self, project_endpoint: str, agent_names: dict, client_factory=OpenAI):
        self._endpoint = project_endpoint.rstrip("/")
        self._names = agent_names
        self._factory = client_factory

    def ask(self, mode: str, text: str, user_token: str, previous_response_id: str | None) -> Reply:
        name = self._names[mode]
        request = {"input": text}
        if mode == "agentobo":
            # AgentBlueprint tokens are only accepted on the agent's own endpoint.
            options = {"base_url": f"{self._endpoint}/agents/{name}/endpoint/protocols/openai",
                       "default_query": {"api-version": "v1"}}
        else:
            options = {"base_url": f"{self._endpoint}/openai/v1"}
            request["extra_body"] = {"agent_reference": {"name": name, "type": "agent_reference"}}
        if previous_response_id:
            # Conversations are not used: they are reported not to work with AgentBlueprint.
            request["previous_response_id"] = previous_response_id
        with self._factory(api_key=user_token, timeout=90, max_retries=0, **options) as client:
            return read_reply(client.responses.create(**request))
