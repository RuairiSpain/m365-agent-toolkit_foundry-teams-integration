import asyncio, json, sys, time
from pathlib import Path

import httpx2 as httpx, jwt, pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from openai import OpenAI
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts"), str(ROOT / "tests")]
import mcp_server, setup_mcp
from mcp_agent import McpAgents

T, APP = "11111111-1111-1111-1111-111111111111", "mcp-app"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ENV = {"TENANT_ID": T, "MCP_APP_ID": APP, "MCP_PUBLIC_URL": "https://mcp.example.net/mcp"}


def token(**over):
    claims = {"aud": APP, "iss": f"https://login.microsoftonline.com/{T}/v2.0", "tid": T, "oid": "u1",
              "scp": "Fabric.Query", "azp": "foundry", "exp": int(time.time()) + 300, **over}
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, KEY, algorithm="RS256")


def verifier():
    return mcp_server.EntraVerifier(T, APP, key_for=lambda _t: KEY.public_key())


@pytest.mark.parametrize("bad", [
    {"aud": "other"}, {"tid": "x"}, {"scp": "Other"}, {"scp": None}, {"idtyp": "app"},
    {"exp": 1}, {"iss": "https://evil"}, {"oid": None},
])
def test_verifier_rejects(bad):
    assert asyncio.run(verifier().verify_token(token(**bad))) is None


def test_verifier_accepts_and_rejects_other_key():
    assert asyncio.run(verifier().verify_token(token())).subject == "u1"
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(jwt.decode(token(), options={"verify_signature": False}), other, algorithm="RS256")
    assert asyncio.run(verifier().verify_token(forged)) is None


class Fabric:
    def __init__(self): self.calls = []
    def run(self, query, tok): self.calls.append((query, tok)); return {"rows": [["user@x"]]}
    def schema(self, tok): return {"rows": []}


def test_mcp_over_http_exchanges_user_token_and_never_leaks_it():
    fabric, incoming, exchanged = Fabric(), token(), []
    server = mcp_server.build_server(ENV, verifier=verifier(), fabric=fabric,
                                     exchange=lambda t: exchanged.append(t) or "SQL-TOKEN")
    headers = {"Accept": "application/json, text/event-stream", "Host": "mcp.example.net"}

    def rpc(method, params):
        return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}

    with TestClient(mcp_server.build_app(server), base_url="https://mcp.example.net") as client:
        assert client.get("/healthz").status_code == 200
        assert client.post("/mcp", json=rpc("tools/list", {}), headers=headers).status_code == 401
        auth = {**headers, "Authorization": f"Bearer {incoming}"}
        init = client.post("/mcp", headers=auth, json=rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}))
        assert init.status_code == 200, init.text
        listed = client.post("/mcp", headers=auth, json=rpc("tools/list", {})).json()
        assert {t["name"] for t in listed["result"]["tools"]} == {"get_schema", "run_sql", "whoami"}
        called = client.post("/mcp", headers=auth, json=rpc("tools/call", {"name": "whoami", "arguments": {}}))
        assert "user@x" in called.text and incoming not in called.text and "SQL-TOKEN" not in called.text
    assert exchanged == [incoming] and fabric.calls[0][1] == "SQL-TOKEN"


def factory(seen, output):
    def handler(request):
        seen.append((str(request.url), request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(200, json={"id": "resp_1", "object": "response", "created_at": 0, "model": "m",
                                         "status": "completed", "output": output, "parallel_tool_calls": False,
                                         "tool_choice": "auto", "tools": []})
    return lambda **kw: OpenAI(http_client=httpx.Client(transport=httpx.MockTransport(handler)), **kw)


NAMES = {"oauth": "a-oauth", "userentra": "a-ue", "agentobo": "a-obo"}


def test_consent_link_is_surfaced():
    seen = []
    out = [{"type": "oauth_consent_request", "id": "o1", "consent_link": "https://consent.example/x"}]
    reply = McpAgents("https://f/api/projects/p", NAMES, factory(seen, out)).ask("oauth", "hi", "USER", None)
    assert "https://consent.example/x" in reply.text and reply.response_id == "resp_1"
    url, auth, body = seen[0]
    assert url.endswith("/api/projects/p/openai/v1/responses") and auth == "Bearer USER"
    assert body["agent_reference"]["name"] == "a-oauth"


def test_agentobo_uses_agent_endpoint_and_previous_response():
    seen = []
    out = [{"type": "message", "id": "m", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": "42", "annotations": []}]}]
    reply = McpAgents("https://f/api/projects/p", NAMES, factory(seen, out)).ask("agentobo", "q", "USER", "resp_0")
    url, _, body = seen[0]
    assert reply.text == "42" and "/agents/a-obo/endpoint/protocols/openai/responses?api-version=v1" in url
    assert body["previous_response_id"] == "resp_0" and "agent_reference" not in body


def test_connection_bodies():
    for mode, auth in (("oauth", "OAuth2"), ("userentra", "UserEntraToken"), ("agentobo", "AgentOnBehalfOfUser")):
        _, body = setup_mcp.connection_body(mode, "https://m/mcp", APP, T, ("c", "s"))
        assert body["properties"]["authType"] == auth
        assert ("credentials" in body["properties"]) == (mode == "oauth")


def test_env_roundtrip(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# c\nA=1\nB=\n")
    setup_mcp.write_env(path, {"B": "2", "C": "3"})
    assert setup_mcp.read_env(path) == {"A": "1", "B": "2", "C": "3"}
