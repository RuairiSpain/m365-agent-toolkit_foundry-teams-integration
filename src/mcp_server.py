"""Fabric SQL as an MCP server. Foundry calls it with a token for the signed-in user.

Same server for all three experiments. Only the way Foundry obtains the incoming token differs.
Incoming token (aud = this MCP app) -> OBO with managed identity -> Azure SQL token -> Fabric.
"""
import asyncio
import logging
import os

import jwt
import msal
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from starlette.responses import JSONResponse

from fabric import FabricSql
from identity import check_sql_token
from sql_guard import UnsafeQuery

log = logging.getLogger("mcp")
SCOPE = "Fabric.Query"
SQL_SCOPES = ["https://database.windows.net/.default"]
SHOWN_CLAIMS = ("aud", "iss", "tid", "azp", "appid", "scp", "idtyp", "oid", "preferred_username", "xms_act_fct", "xms_sub_fct")


def safe_claims(token: str) -> dict:
    """Selected claims for diagnostics. Never returns the token."""
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return {"error": "not a JWT"}
    return {k: claims[k] for k in SHOWN_CLAIMS if k in claims}


class EntraVerifier:
    def __init__(self, tenant_id: str, app_id: str, key_for=None):
        self.tenant_id, self.app_id = tenant_id, app_id
        self.issuer = f"https://login.microsoftonline.com/{tenant_id}/v2.0"
        if key_for is None:
            jwks = jwt.PyJWKClient(f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys")
            key_for = lambda token: jwks.get_signing_key_from_jwt(token).key
        self._key_for = key_for

    def _verify(self, token: str) -> dict:
        claims = jwt.decode(
            token, self._key_for(token), algorithms=["RS256"],
            audience=[self.app_id, f"api://{self.app_id}"], issuer=self.issuer,
            options={"require": ["exp", "aud", "iss"]},
        )
        if claims.get("tid") != self.tenant_id or not claims.get("oid"):
            raise jwt.InvalidTokenError("wrong tenant or no user")
        if claims.get("idtyp") == "app" or SCOPE not in claims.get("scp", "").split():
            raise jwt.InvalidTokenError("not a delegated token with the required scope")
        return claims

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await asyncio.to_thread(self._verify, token)
        except jwt.PyJWTError as err:
            log.warning("Rejected token: %s claims=%s", err, safe_claims(token))
            return None
        log.info("Accepted token claims=%s", safe_claims(token))
        return AccessToken(
            token=token, client_id=claims.get("azp", ""), scopes=claims["scp"].split(),
            expires_at=claims["exp"], subject=claims["oid"], claims=claims,
        )


class SqlTokenExchange:
    """OBO. The MCP app proves itself with its managed identity, so no secret."""

    def __init__(self, tenant_id: str, app_id: str, managed_identity_client_id: str):
        self._args = (tenant_id, app_id, managed_identity_client_id)
        self._app = None

    def _client(self):
        if self._app is None:
            tenant_id, app_id, mi = self._args
            identity = msal.ManagedIdentityClient(
                msal.UserAssignedManagedIdentity(client_id=mi), http_client=__import__("requests").Session())

            def assertion():
                return identity.acquire_token_for_client(resource="api://AzureADTokenExchange")["access_token"]

            self._app = msal.ConfidentialClientApplication(
                app_id, authority=f"https://login.microsoftonline.com/{tenant_id}",
                client_credential={"client_assertion": assertion})
        return self._app

    def __call__(self, user_token: str) -> str:
        result = self._client().acquire_token_on_behalf_of(user_assertion=user_token, scopes=SQL_SCOPES)
        if "access_token" not in result:
            log.error("OBO failed: %s %s", result.get("error"), result.get("error_description"))
            raise PermissionError(f"OBO to Azure SQL failed: {result.get('error')}")
        check_sql_token(result["access_token"], self._args[0])
        return result["access_token"]


def build_server(env=os.environ, verifier=None, exchange=None, fabric=None) -> MCPServer:
    tenant_id, app_id = env["TENANT_ID"], env["MCP_APP_ID"]
    verifier = verifier or EntraVerifier(tenant_id, app_id)
    exchange = exchange or SqlTokenExchange(tenant_id, app_id, env["MCP_MI_CLIENT_ID"])
    fabric = fabric or FabricSql(env["FABRIC_SQL_SERVER"], env["FABRIC_SQL_DATABASE"])
    server = MCPServer(
        "fabric-sql", token_verifier=verifier,
        auth=AuthSettings(issuer_url=f"https://login.microsoftonline.com/{tenant_id}/v2.0",
                          resource_server_url=env["MCP_PUBLIC_URL"], required_scopes=[SCOPE]),
    )

    async def as_user(work) -> dict:
        incoming = get_access_token()
        if incoming is None:
            return {"error": "No user token."}
        try:
            return await asyncio.to_thread(lambda: work(exchange(incoming.token)))
        except (UnsafeQuery, PermissionError) as err:
            return {"error": str(err)}
        except Exception:
            log.exception("Fabric call failed")
            return {"error": "Query failed. Check table and column names, or the user may lack access."}

    @server.tool()
    async def get_schema() -> dict:
        """List tables and columns visible to the signed-in user."""
        return await as_user(fabric.schema)

    @server.tool()
    async def run_sql(query: str) -> dict:
        """Run one read-only T-SQL SELECT against Fabric as the signed-in user."""
        return await as_user(lambda token: fabric.run(query, token))

    @server.tool()
    async def whoami() -> dict:
        """Diagnostics: show how the user's identity arrived, and who Fabric SQL sees."""
        incoming = get_access_token()
        return {
            "incoming_token": safe_claims(incoming.token) if incoming else None,
            "fabric": await as_user(lambda token: fabric.run("SELECT SUSER_SNAME() AS sql_user", token)),
        }

    @server.custom_route("/healthz", methods=["GET"])
    async def health(_request):
        return JSONResponse({"status": "ok"})

    return server


def build_app(server: MCPServer):
    return server.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")


if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    if os.environ.get("MCP_APP_ID", "pending") == "pending":
        # Not configured yet: answer health checks only, so the deployment stays healthy.
        from starlette.applications import Starlette
        from starlette.routing import Route
        app = Starlette(routes=[Route("/healthz", lambda r: JSONResponse({"status": "not configured"}))])
    else:
        import mssql_python  # noqa: F401  fail at start-up if the SQL driver cannot load
        app = build_app(build_server())
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
