"""Set up one MCP authentication experiment. Run after `atk provision` and `atk deploy`.

  python scripts/setup_mcp.py --mode oauth --grant-consent --allow-secret
  python scripts/setup_mcp.py --mode userentra --grant-consent
  python scripts/setup_mcp.py --mode agentobo --grant-consent

Needs `az login` with rights to manage app registrations, Foundry project connections and agents.
--grant-consent gives tenant-wide admin consent for the listed delegated scopes. It needs an admin.
--allow-secret is required for oauth: it creates a client secret and stores it in the Foundry connection.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
from setup_identity import ARM, AZURE_SQL_APP, GRAPH, az, rest

MCP_SCOPE = "Fabric.Query"
INSTRUCTIONS_EXTRA = "\nIf asked who you are acting as, call whoami and report the result."


def read_env(path: Path) -> dict:
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {k.strip(): v.strip() for k, v in pairs}


def write_env(path: Path, updates: dict):
    lines = path.read_text().splitlines()
    for key, value in updates.items():
        new = f"{key}={value}"
        index = next((i for i, line in enumerate(lines) if line.startswith(f"{key}=")), None)
        if index is None:
            lines.append(new)
        else:
            lines[index] = new
    path.write_text("\n".join(lines) + "\n")


def connection_body(mode: str, mcp_url: str, mcp_app_id: str, tenant: str, client=None) -> tuple[str, dict]:
    """Return (api-version, body) for the Foundry project connection of one experiment."""
    scope = f"api://{mcp_app_id}/{MCP_SCOPE}"
    base = {"category": "RemoteTool", "target": mcp_url, "metadata": {"type": "generic_mcp"}}
    if mode == "oauth":
        login = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0"
        return "2025-04-01-preview", {"properties": {
            **base, "authType": "OAuth2",
            "credentials": {"clientId": client[0], "clientSecret": client[1]},
            "authorizationUrl": f"{login}/authorize", "tokenUrl": f"{login}/token",
            "refreshUrl": f"{login}/token", "scopes": [scope, "offline_access"],
        }}
    if mode == "userentra":
        # Sources differ on where `audience` goes, so send both.
        audience = f"api://{mcp_app_id}"
        return "2025-04-01-preview", {"properties": {
            **base, "authType": "UserEntraToken", "audience": audience,
            "metadata": {"type": "generic_mcp", "audience": audience},
        }}
    if mode == "agentobo":
        return "2025-06-01", {"properties": {**base, "authType": "AgentOnBehalfOfUser", "scopes": [scope]}}
    raise ValueError(mode)


def ensure_app(display: str) -> dict:
    found = rest("get", f"{GRAPH}/applications?$filter=displayName eq '{display}'")["value"]
    if len(found) > 1:
        sys.exit(f"More than one app named {display}.")
    return found[0] if found else rest("post", f"{GRAPH}/applications",
                                       {"displayName": display, "signInAudience": "AzureADMyOrg"})


def ensure_sp(app_id: str) -> dict:
    for _ in range(6):
        sp = az("ad", "sp", "show", "--id", app_id, check=False) or az("ad", "sp", "create", "--id", app_id, check=False)
        if sp:
            return sp
        time.sleep(10)  # directory replication
    sys.exit(f"Could not create the service principal for {app_id}.")


def add_permission(client_app: dict, resource_app_id: str, scope_id: str):
    app = rest("get", f"{GRAPH}/applications/{client_app['id']}")
    access = app.get("requiredResourceAccess", [])
    entry = next((r for r in access if r["resourceAppId"] == resource_app_id), None)
    if not entry:
        entry = {"resourceAppId": resource_app_id, "resourceAccess": []}
        access.append(entry)
    if not any(a["id"] == scope_id for a in entry["resourceAccess"]):
        entry["resourceAccess"].append({"id": scope_id, "type": "Scope"})
        rest("patch", f"{GRAPH}/applications/{app['id']}", {"requiredResourceAccess": access})


def consent(grant: bool, client_sp: str, resource_sp: str, scope: str, label: str):
    if not grant:
        print(f"CONSENT NEEDED ({label}): scope '{scope}'. Rerun with --grant-consent as an admin.")
        return
    flt = f"clientId eq '{client_sp}' and resourceId eq '{resource_sp}'"
    found = [g for g in rest("get", f"{GRAPH}/oauth2PermissionGrants?$filter={flt}")["value"]
             if g["consentType"] == "AllPrincipals"]
    if not found:
        rest("post", f"{GRAPH}/oauth2PermissionGrants",
             {"clientId": client_sp, "consentType": "AllPrincipals", "resourceId": resource_sp, "scope": scope})
    elif scope not in found[0]["scope"].split():
        rest("patch", f"{GRAPH}/oauth2PermissionGrants/{found[0]['id']}",
             {"scope": f"{found[0]['scope']} {scope}".strip()})
    print(f"Admin consent in place: {label} -> {scope}")


def scope_id(sp: dict, value: str) -> str:
    return next(s["id"] for s in sp["oauth2PermissionScopes"] if s["value"] == value)


def setup_mcp_app(env: dict, grant: bool) -> tuple[dict, dict]:
    app = ensure_app(f"{env['MCP_WEBAPP_NAME']}-api")
    url, app_id = f"{GRAPH}/applications/{app['id']}", app["appId"]
    scopes = (app.get("api") or {}).get("oauth2PermissionScopes") or []
    if not any(s["value"] == MCP_SCOPE for s in scopes):
        scopes.append({
            "id": str(uuid.uuid4()), "value": MCP_SCOPE, "type": "User", "isEnabled": True,
            "adminConsentDisplayName": "Query Fabric", "adminConsentDescription": "Query Fabric as the user",
            "userConsentDisplayName": "Query Fabric", "userConsentDescription": "Query Fabric as you",
        })
    rest("patch", url, {"identifierUris": [f"api://{app_id}"],
                        "api": {"requestedAccessTokenVersion": 2, "oauth2PermissionScopes": scopes}})
    sql_sp = az("ad", "sp", "show", "--id", AZURE_SQL_APP)
    add_permission(app, AZURE_SQL_APP, scope_id(sql_sp, "user_impersonation"))
    sp = ensure_sp(app_id)
    body = {"name": "mcp-obo", "issuer": f"https://login.microsoftonline.com/{env['TENANT_ID']}/v2.0",
            "subject": env["MCP_MI_PRINCIPAL_ID"], "audiences": ["api://AzureADTokenExchange"]}
    fics = {c["name"]: c for c in rest("get", f"{url}/federatedIdentityCredentials")["value"]}
    if "mcp-obo" not in fics:
        rest("post", f"{url}/federatedIdentityCredentials", body)
    elif fics["mcp-obo"]["subject"] != body["subject"]:
        rest("patch", f"{url}/federatedIdentityCredentials/{fics['mcp-obo']['id']}", body)
    consent(grant, sp["id"], sql_sp["id"], "user_impersonation", "MCP server -> Azure SQL")
    az("webapp", "config", "appsettings", "set", "-g", env["AZURE_RESOURCE_GROUP_NAME"],
       "-n", env["MCP_WEBAPP_NAME"], "--settings", f"MCP_APP_ID={app_id}")
    return app, rest("get", f"{GRAPH}/servicePrincipals/{sp['id']}")


def foundry_rest(method: str, url: str, body=None, merge=False) -> dict:
    from azure.identity import AzureCliCredential
    token = AzureCliCredential().get_token("https://ai.azure.com/.default").token
    request = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/merge-patch+json" if merge else "application/json",
    })
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as err:
        sys.exit(f"{method} {url} failed: {err.code} {err.read().decode(errors='replace')[:1000]}")


def create_agent(endpoint: str, name: str, model: str, mcp_url: str, connection: str):
    from azure.ai.projects import AIProjectClient
    from azure.ai.projects.models import MCPTool, PromptAgentDefinition
    from azure.identity import AzureCliCredential
    from agent import INSTRUCTIONS

    project = AIProjectClient(endpoint=endpoint, credential=AzureCliCredential())
    tool = MCPTool(server_label="fabric", server_url=mcp_url, project_connection_id=connection,
                   require_approval="never", allowed_tools=["get_schema", "run_sql", "whoami"])
    agent = project.agents.create_version(agent_name=name, definition=PromptAgentDefinition(
        model=model, instructions=INSTRUCTIONS + INSTRUCTIONS_EXTRA, tools=[tool]))
    print(f"Created agent {agent.name} version {agent.version}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True, choices=["oauth", "userentra", "agentobo"])
    parser.add_argument("--env", default="dev")
    parser.add_argument("--grant-consent", action="store_true")
    parser.add_argument("--allow-secret", action="store_true")
    args = parser.parse_args()
    if args.mode == "oauth" and not args.allow_secret:
        sys.exit("oauth mode creates a client secret. Check your policy, then rerun with --allow-secret.")

    env_path = ROOT / "env" / f".env.{args.env}"
    env = read_env(env_path)
    needed = ["AZURE_SUBSCRIPTION_ID", "AZURE_RESOURCE_GROUP_NAME", "FOUNDRY_ACCOUNT_NAME", "FOUNDRY_PROJECT_NAME",
              "FOUNDRY_AGENT_NAME", "FOUNDRY_MODEL", "TENANT_ID", "WEBAPP_NAME", "SSO_APP_ID",
              "MCP_WEBAPP_NAME", "MCP_URL", "MCP_MI_PRINCIPAL_ID"]
    missing = [k for k in needed if env.get(k, "") in ("", "pending")]
    if missing:
        sys.exit(f"Missing in {env_path.name}: {', '.join(missing)}")

    mode, tenant = args.mode, env["TENANT_ID"]
    endpoint = (f"https://{env['FOUNDRY_ACCOUNT_NAME']}.services.ai.azure.com"
                f"/api/projects/{env['FOUNDRY_PROJECT_NAME']}")
    mcp_app, mcp_sp = setup_mcp_app(env, args.grant_consent)
    mcp_app_id = mcp_app["appId"]
    write_env(env_path, {"MCP_APP_ID": mcp_app_id})

    connection = f"fabric-mcp-{mode}"
    connection_url = (f"{ARM}/subscriptions/{env['AZURE_SUBSCRIPTION_ID']}/resourceGroups/"
                      f"{env['AZURE_RESOURCE_GROUP_NAME']}/providers/Microsoft.CognitiveServices/accounts/"
                      f"{env['FOUNDRY_ACCOUNT_NAME']}/projects/{env['FOUNDRY_PROJECT_NAME']}/connections/{connection}")
    client = None
    if mode == "oauth":
        client_app = ensure_app(f"{env['MCP_WEBAPP_NAME']}-foundry-client")
        client_sp = ensure_sp(client_app["appId"])
        add_permission(client_app, mcp_app_id, scope_id(mcp_sp, MCP_SCOPE))
        consent(args.grant_consent, client_sp["id"], mcp_sp["id"], MCP_SCOPE, "Foundry OAuth client -> MCP")
        secret = az("ad", "app", "credential", "reset", "--id", client_app["appId"],
                    "--display-name", "foundry-connection", "--years", "1")["password"]
        client = (client_app["appId"], secret)

    version, body = connection_body(mode, env["MCP_URL"], mcp_app_id, tenant, client)
    created = rest("put", f"{connection_url}?api-version={version}", body)
    if mode == "oauth":
        redirect = (created.get("properties") or {}).get("redirectUrl")
        if not redirect:
            sys.exit("No redirectUrl returned. Add the redirect URL shown in the Foundry portal to the client app.")
        rest("patch", f"{GRAPH}/applications/{client_app['id']}", {"web": {"redirectUris": [redirect]}})
        print("Redirect URL registered on the OAuth client app.")

    name = f"{env['FOUNDRY_AGENT_NAME']}-{mode}"
    create_agent(endpoint, name, env["FOUNDRY_MODEL"], env["MCP_URL"], connection)

    # The proxy calls Foundry as the user, so the SSO app needs a delegated permission.
    sso_app = rest("get", f"{GRAPH}/applications(appId='{env['SSO_APP_ID']}')")
    sso_sp = ensure_sp(env["SSO_APP_ID"])
    if mode in ("oauth", "userentra"):
        found = rest("get", f"{GRAPH}/servicePrincipals?$filter=servicePrincipalNames/any(n:n eq 'https://ai.azure.com')")
        if not found["value"]:
            sys.exit("No service principal for https://ai.azure.com in this tenant.")
        ai = found["value"][0]
        add_permission(sso_app, ai["appId"], scope_id(ai, "user_impersonation"))
        consent(args.grant_consent, sso_sp["id"], ai["id"], "user_impersonation", "SSO app -> Foundry")
    else:
        agent_url = f"{endpoint}/agents/{name}?api-version=v1"
        agent = foundry_rest("GET", agent_url)
        blueprint = (agent.get("blueprint") or {}).get("client_id")
        if not blueprint:
            sys.exit("This agent has no blueprint.client_id, so AgentBlueprint cannot be used in this project.")
        blueprint_sp = ensure_sp(blueprint)
        consent(args.grant_consent, blueprint_sp["id"], mcp_sp["id"], MCP_SCOPE, "Agent blueprint -> MCP")
        add_permission(sso_app, blueprint, scope_id(blueprint_sp, "access_agent"))
        consent(args.grant_consent, sso_sp["id"], blueprint_sp["id"], "access_agent", "SSO app -> agent blueprint")
        # Replaces the scheme list on this experimental agent only.
        foundry_rest("PATCH", agent_url, {"agent_endpoint": {"authorization_schemes": [
            {"type": "AgentBlueprint", "isolation_key_source": {"kind": "Entra"}}]}}, merge=True)
        obo_scope = f"api://{blueprint}/access_agent"
        az("webapp", "config", "appsettings", "set", "-g", env["AZURE_RESOURCE_GROUP_NAME"],
           "-n", env["WEBAPP_NAME"], "--settings", f"AGENT_OBO_SCOPE={obo_scope}")
        write_env(env_path, {"AGENT_OBO_SCOPE": obo_scope})

    if mode != "agentobo":
        print("Users also need 'Foundry Agent Consumer' (or 'Foundry User') on the Foundry project.")
    print(f"Done. In Teams send: /mode {mode}   then: who are you acting as?")


if __name__ == "__main__":
    main()
