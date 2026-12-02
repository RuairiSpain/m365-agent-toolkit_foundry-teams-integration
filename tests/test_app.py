import json, re, sys
from pathlib import Path
from aiohttp.test_utils import TestClient, TestServer
import asyncio

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
T = "11111111-1111-1111-1111-111111111111"


def settings_from_bicep():
    """Use the exact app setting names the Bicep deploys."""
    bicep = (ROOT / "infra/main.bicep").read_text()
    env = {}
    for name, value in re.findall(r"\{ name: '([A-Z0-9_]+)', value: (.+?) \}\n", bicep):
        env[name] = value.strip("'") if value.startswith("'") and "$" not in value else T
    env["FOUNDRY_PROJECT_ENDPOINT"] = "https://x.services.ai.azure.com/api/projects/p"
    env["AGENT_MODE"] = "direct"
    return env


def test_app_builds_and_requires_bot_token():
    from app import build_web_app

    async def go():
        async with TestClient(TestServer(build_web_app(settings_from_bicep()))) as client:
            assert (await client.get("/healthz")).status == 200
            assert (await client.post("/api/messages", json={"type": "message"})).status == 401
            bad = await client.post("/api/messages", json={}, headers={"Authorization": "Bearer junk"})
            assert bad.status == 401
    asyncio.run(go())


def test_agent_definition():
    from create_agent import definition
    assert [t.name for t in definition("m").tools] == ["get_schema", "run_sql"]
