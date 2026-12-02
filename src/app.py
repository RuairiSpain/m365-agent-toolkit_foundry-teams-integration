"""Teams proxy (custom engine agent): Teams <-> this app <-> Foundry agent, with Fabric SQL via OBO."""
import asyncio
import logging
import os
import re
from collections import OrderedDict

from aiohttp import web
from azure.ai.projects import AIProjectClient
from azure.identity import ManagedIdentityCredential
from microsoft_agents.activity.config import load_configuration_from_env
from microsoft_agents.authentication.msal import MsalConnectionManager
from microsoft_agents.hosting.aiohttp import CloudAdapter, jwt_authorization_middleware, start_agent_process
from microsoft_agents.hosting.core import (
    AgentApplication, ApplicationOptions, Authorization, MemoryStorage, TurnContext, TurnState,
)

from agent import FoundryAgent
from fabric import FabricSql
from identity import check_sql_token, check_user_token
from mcp_agent import FOUNDRY_SCOPE, MODES, McpAgents

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("proxy")
HANDLER = "SQL"


class Bounded(OrderedDict):
    def put(self, key, value, limit=5000):
        self[key] = value
        while len(self) > limit:
            self.popitem(last=False)


def build_web_app(env=os.environ) -> web.Application:
    config = load_configuration_from_env(env)
    storage = MemoryStorage()  # MVP: single instance. Use Blob or Cosmos DB storage to scale out.
    connections = MsalConnectionManager(config=config)
    adapter = CloudAdapter(connection_manager=connections)
    auth = Authorization(
        storage, connections,
        config=config.get_section("AGENTAPPLICATION").get_section("USERAUTHORIZATION"),
    )
    bot = AgentApplication[TurnState](ApplicationOptions(storage=storage, adapter=adapter), authorization=auth)

    tenant_id = env["TENANT_ID"]
    fabric = FabricSql(env["FABRIC_SQL_SERVER"], env["FABRIC_SQL_DATABASE"])
    project = AIProjectClient(
        endpoint=env["FOUNDRY_PROJECT_ENDPOINT"],
        credential=ManagedIdentityCredential(client_id=env["BOT_CLIENT_ID"]),
    )
    agent = FoundryAgent(project.get_openai_client(), env["FOUNDRY_AGENT_NAME"], fabric)
    conversations, seen, locks = Bounded(), Bounded(), Bounded()
    mcp_agents = McpAgents(env["FOUNDRY_PROJECT_ENDPOINT"], {m: env[f"AGENT_NAME_{m.upper()}"] for m in MODES[1:]})
    default_mode = env.get("AGENT_MODE", "direct")
    if default_mode not in MODES:
        raise ValueError(f"AGENT_MODE must be one of {MODES}")
    modes, previous = Bounded(), Bounded()

    def downstream(mode: str):
        """Scope the proxy needs to call Foundry as the user, and the audiences it may come back with."""
        if mode != "agentobo":
            return FOUNDRY_SCOPE, {"https://ai.azure.com", "https://ai.azure.com/"}
        scope = env.get("AGENT_OBO_SCOPE", "pending")
        if not scope.startswith("api://"):
            raise PermissionError("agentobo is not set up. Run scripts/setup_mcp.py --mode agentobo.")
        resource = scope.rsplit("/", 1)[0]
        return scope, {resource, resource.removeprefix("api://")}

    async def ask_via_mcp(context: TurnContext, mode: str, key, oid: str, text: str) -> str:
        try:
            scope, audiences = downstream(mode)
            exchanged = await auth.exchange_token(
                context, scopes=[scope], auth_handler_id=HANDLER, exchange_connection="SSO")
            token = check_user_token(exchanged.token, tenant_id, oid, audiences)
            state = previous.get((*key, mode))
            last = state[1] if state and state[0] == oid else None
            reply = await asyncio.to_thread(mcp_agents.ask, mode, text, token, last)
        except Exception as err:
            log.exception("MCP mode %s failed", mode)
            previous.pop((*key, mode), None)
            # Experiment build: show the reason in chat so the modes can be compared.
            return f"Mode '{mode}' failed: {type(err).__name__}: {str(err)[:600]}"
        if reply.response_id:
            previous.put((*key, mode), (oid, reply.response_id))
        return reply.text

    def personal(context: TurnContext) -> bool:
        return context.activity.conversation.conversation_type in (None, "personal")

    @bot.error
    async def on_error(context: TurnContext, err: Exception):
        # Includes OBO failures during sign-in, for example missing admin consent.
        log.error("Unhandled turn error", exc_info=err)
        await context.send_activity("Sign-in or processing failed. Check admin consent, then try again.")

    @bot.message("/signout")
    async def sign_out(context: TurnContext, _state: TurnState):
        await auth.sign_out(context, HANDLER)
        key = (context.activity.conversation.id, context.activity.from_property.id)
        conversations.pop(key, None)
        for mode in MODES:
            previous.pop((*key, mode), None)
        await context.send_activity("Signed out.")

    @bot.message(re.compile(r"^\s*/mode\b.*", re.IGNORECASE))
    async def set_mode(context: TurnContext, _state: TurnState):
        key = (context.activity.conversation.id, context.activity.from_property.id)
        parts = context.activity.text.split()
        if len(parts) > 1 and parts[1].lower() in MODES:
            modes.put(key, parts[1].lower())
        await context.send_activity(f"Mode: {modes.get(key, default_mode)}. Options: {', '.join(MODES)}.")

    @bot.activity("message", auth_handlers=[HANDLER])
    async def on_message(context: TurnContext, _state: TurnState):
        activity = context.activity
        text = (activity.text or "").strip()
        if not personal(context):
            # Answers reflect one user's permissions, so never post them to a shared chat.
            await context.send_activity("Please message me in a 1:1 chat.")
            return
        if not text or activity.id in seen:
            return
        seen.put(activity.id, True)
        await context.send_activity("Checking Fabric...")
        try:
            token = (await auth.get_token(context, HANDLER)).token
            oid = check_sql_token(token, tenant_id)
            key = (activity.conversation.id, activity.from_property.id)
            if key not in locks:
                locks.put(key, asyncio.Lock())
            async with locks[key]:
                mode = modes.get(key, default_mode)
                if mode != "direct":
                    answer = await ask_via_mcp(context, mode, key, oid, text)
                    await context.send_activity(answer)
                    return
                state = conversations.get(key)
                if not state or state[0] != oid:
                    state = (oid, await asyncio.to_thread(agent.new_conversation))
                    conversations.put(key, state)
                answer = await asyncio.to_thread(agent.ask, state[1], text, token)
        except PermissionError as err:
            log.warning("Token rejected: %s", err)
            answer = "I could not verify your sign-in. Send /signout, then try again."
        except Exception:
            log.exception("Turn failed")
            answer = "Something went wrong. Please try again."
        await context.send_activity(answer)

    async def messages(request: web.Request):
        return await start_agent_process(request, request.app["bot"], request.app["adapter"])

    async def health(_request):
        return web.json_response({"status": "ok"})

    @web.middleware
    async def auth_except_health(request, handler):
        if request.path == "/healthz":
            return await handler(request)
        return await jwt_authorization_middleware(request, handler)

    app = web.Application(middlewares=[auth_except_health])
    app["agent_configuration"] = config
    app["bot"], app["adapter"] = bot, adapter
    app.router.add_post("/api/messages", messages)
    app.router.add_get("/healthz", health)
    return app


if __name__ == "__main__":
    import mssql_python  # noqa: F401  fail at start-up if the SQL driver cannot load

    web.run_app(build_web_app(), host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
