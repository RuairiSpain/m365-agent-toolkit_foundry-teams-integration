"""Drive real SDK routing with a fake Bot Service user-token client."""
import asyncio, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import jwt

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from microsoft_agents.activity import Activity, TokenResponse
from microsoft_agents.hosting.core import ClaimsIdentity, TurnContext
from microsoft_agents.hosting.core.connector import UserTokenClientBase
from microsoft_agents.authentication.msal import MsalAuth
import app as proxy
from test_app import settings_from_bicep, T


def tok(**c): return jwt.encode(c, "k" * 32)


def test_signed_in_message_does_obo_and_queries_as_user(monkeypatch):
    sso = tok(ver="2.0", azp="sso-app", aud="sso-app", tid=T)
    sql = tok(aud="https://database.windows.net/", tid=T, oid="user-1", scp="user_impersonation")
    obo, asked, sent = [], [], []

    async def fake_obo(self, scopes, user_assertion):
        obo.append((self.config.auth_type, scopes, user_assertion)); return sql

    monkeypatch.setattr(MsalAuth, "acquire_token_on_behalf_of", fake_obo)
    monkeypatch.setattr(proxy.FoundryAgent, "new_conversation", lambda self: "conv")
    monkeypatch.setattr(proxy.FoundryAgent, "ask", lambda self, c, t, token: asked.append((t, token)) or "answer")

    async def go():
        web_app = proxy.build_web_app(settings_from_bicep())
        user_tokens = AsyncMock()
        user_tokens.user_token.get_token = user_tokens.get_user_token = AsyncMock(return_value=TokenResponse(token=sso))
        user_tokens.get_token_or_sign_in_resource = AsyncMock(
            return_value=SimpleNamespace(token_response=TokenResponse(token=sso), sign_in_resource=None))
        adapter = AsyncMock()
        adapter.send_activities = AsyncMock(side_effect=lambda ctx, acts: sent.extend(a.text for a in acts) or [])
        activity = Activity.model_validate({
            "type": "message", "id": "1", "text": "total sales?", "channelId": "msteams",
            "from": {"id": "u"}, "recipient": {"id": "b"}, "serviceUrl": "https://x",
            "conversation": {"id": "c", "conversationType": "personal"},
        })
        context = TurnContext(adapter, activity, ClaimsIdentity({"aud": "bot"}, True))
        context.services.set(UserTokenClientBase, user_tokens) if hasattr(context.services, "set") \
            else context.services.__setitem__(UserTokenClientBase, user_tokens)
        await web_app["bot"].on_turn(context)

    asyncio.run(go())
    assert obo[0] == ("FederatedCredentials", ["https://database.windows.net/.default"], sso)
    assert asked == [("total sales?", sql)]
    assert sent[-1] == "answer"


def test_mode_switch_exchanges_a_foundry_token_for_the_same_user(monkeypatch):
    sso = tok(ver="2.0", azp="sso-app", aud="sso-app", tid=T)
    sql = tok(aud="https://database.windows.net/", tid=T, oid="user-1", scp="user_impersonation")
    foundry = tok(aud="https://ai.azure.com", tid=T, oid="user-1", scp="user_impersonation")
    scopes_seen, asked, sent = [], [], []

    async def fake_obo(self, scopes, user_assertion):
        scopes_seen.append(scopes[0]); return foundry if "ai.azure.com" in scopes[0] else sql

    monkeypatch.setattr(MsalAuth, "acquire_token_on_behalf_of", fake_obo)
    monkeypatch.setattr(proxy.McpAgents, "ask",
                        lambda self, *a: asked.append(a) or SimpleNamespace(text="mcp answer", response_id="r1"))

    async def go():
        web_app = proxy.build_web_app(settings_from_bicep())
        user_tokens = AsyncMock()
        user_tokens.user_token.get_token = user_tokens.get_user_token = AsyncMock(return_value=TokenResponse(token=sso))
        user_tokens.get_token_or_sign_in_resource = AsyncMock(
            return_value=SimpleNamespace(token_response=TokenResponse(token=sso), sign_in_resource=None))
        adapter = AsyncMock()
        adapter.send_activities = AsyncMock(side_effect=lambda ctx, acts: sent.extend(a.text for a in acts) or [])
        for number, text in enumerate(["/mode oauth", "first", "second"]):
            activity = Activity.model_validate({
                "type": "message", "id": str(number), "text": text, "channelId": "msteams",
                "from": {"id": "u"}, "recipient": {"id": "b"}, "serviceUrl": "https://x",
                "conversation": {"id": "c", "conversationType": "personal"}})
            context = TurnContext(adapter, activity, ClaimsIdentity({"aud": "bot"}, True))
            context.services.set(UserTokenClientBase, user_tokens) if hasattr(context.services, "set") \
                else context.services.__setitem__(UserTokenClientBase, user_tokens)
            await web_app["bot"].on_turn(context)

    asyncio.run(go())
    assert sent[0].startswith("Mode: oauth")
    assert "https://ai.azure.com/.default" in scopes_seen
    assert asked == [("oauth", "first", foundry, None), ("oauth", "second", foundry, "r1")]
    assert sent[-1] == "mcp answer"
