"""Idempotent post-ARM setup: SSO app registration, federated credentials, bot OAuth connection.

Creates NO client secret or certificate. Needs `az login` with rights to create app registrations.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import uuid

GRAPH = "https://graph.microsoft.com/v1.0"
ARM = "https://management.azure.com"
BOT_TOKEN_STORE = "5b404cf4-a79d-4cfe-b866-24bf8e1a4921"
AZURE_SQL_APP = "022907d3-0f1b-48f7-badc-1ba6abab6d66"
FIC_PROVIDER = "AAD v2 with Federated Credentials"
REDIRECT = "https://token.botframework.com/.auth/web/redirect"
TEAMS_CLIENTS = [
    "1fec8e78-bce4-4aaf-ab1b-5451cc387264",  # Teams desktop and mobile
    "5e3ce6c0-2b1f-4285-8d4b-75ee78787346",  # Teams web
]


def b64guid(value: str) -> str:
    return base64.urlsafe_b64encode(uuid.UUID(value).bytes_le).decode().rstrip("=")


def token_store_subject(tenant: str, unique_id: str) -> str:
    return f"/eid1/c/pub/t/{b64guid(tenant)}/a/{b64guid(BOT_TOKEN_STORE)}/{unique_id}"


def az(*args, check=True):
    done = subprocess.run(["az", *args, "-o", "json"], capture_output=True, text=True, shell=os.name == "nt")
    if done.returncode:
        if check:
            sys.exit(f"az {' '.join(args[:3])} failed:\n{done.stderr}")
        return None
    return json.loads(done.stdout) if done.stdout.strip() else None


def rest(method, url, body=None):
    args = ["rest", "--method", method, "--url", url]
    if body is None:
        return az(*args)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "body.json")
        with open(path, "w") as f:
            json.dump(body, f)
        return az(*args, "--headers", "Content-Type=application/json", "--body", f"@{path}")


def main():
    e = os.environ
    tenant, sub, rg = e["TENANT_ID"], e["AZURE_SUBSCRIPTION_ID"], e["AZURE_RESOURCE_GROUP_NAME"]
    bot_name, bot_id, principal = e["BOT_NAME"], e["BOT_ID"], e["BOT_MI_PRINCIPAL_ID"]
    webapp = e["WEBAPP_NAME"]
    resource = f"api://botid-{bot_id}"
    display = f"{bot_name}-sso"

    found = rest("get", f"{GRAPH}/applications?$filter=displayName eq '{display}'")["value"]
    if len(found) > 1:
        sys.exit(f"More than one app named {display}. Remove duplicates first.")
    app = found[0] if found else rest("post", f"{GRAPH}/applications",
                                      {"displayName": display, "signInAudience": "AzureADMyOrg"})
    obj, app_id = app["id"], app["appId"]
    url = f"{GRAPH}/applications/{obj}"

    scopes = (app.get("api") or {}).get("oauth2PermissionScopes") or []
    scope = next((s for s in scopes if s["value"] == "defaultScopes"), None)
    if not scope:
        scope = {
            "id": str(uuid.uuid4()), "value": "defaultScopes", "type": "User", "isEnabled": True,
            "adminConsentDisplayName": "Access the agent", "adminConsentDescription": "Access the agent as the user",
            "userConsentDisplayName": "Access the agent", "userConsentDescription": "Access the agent as you",
        }
        scopes.append(scope)
    # v2 tokens and the scope must exist before pre-authorisation can reference it.
    rest("patch", url, {"api": {"requestedAccessTokenVersion": 2, "oauth2PermissionScopes": scopes}})

    sql_sp = az("ad", "sp", "show", "--id", AZURE_SQL_APP)
    sql_scope = next(s["id"] for s in sql_sp["oauth2PermissionScopes"] if s["value"] == "user_impersonation")
    rest("patch", url, {
        "identifierUris": [resource],
        "web": {"redirectUris": [REDIRECT]},
        "api": {
            "requestedAccessTokenVersion": 2, "oauth2PermissionScopes": scopes,
            "preAuthorizedApplications": [{"appId": c, "delegatedPermissionIds": [scope["id"]]} for c in TEAMS_CLIENTS],
        },
        "requiredResourceAccess": [
            {"resourceAppId": AZURE_SQL_APP, "resourceAccess": [{"id": sql_scope, "type": "Scope"}]},
            {"resourceAppId": app_id, "resourceAccess": [{"id": scope["id"], "type": "Scope"}]},
            # Keep anything added by setup_mcp.py.
            *[r for r in app.get("requiredResourceAccess", []) if r["resourceAppId"] not in (AZURE_SQL_APP, app_id)],
        ],
    })
    if not az("ad", "sp", "show", "--id", app_id, check=False):
        az("ad", "sp", "create", "--id", app_id)

    existing = {c["name"]: c for c in rest("get", f"{url}/federatedIdentityCredentials")["value"]}
    store = existing.get("bot-token-store")
    unique_id = store["subject"].rsplit("/", 1)[1] if store else str(uuid.uuid4())
    wanted = {
        "bot-token-store": token_store_subject(tenant, unique_id),  # sign-in via Bot Service
        "proxy-obo": principal,  # OBO from the proxy, using its managed identity
    }
    for name, subject in wanted.items():
        body = {"name": name, "issuer": f"https://login.microsoftonline.com/{tenant}/v2.0",
                "subject": subject, "audiences": ["api://AzureADTokenExchange"]}
        if name not in existing:
            rest("post", f"{url}/federatedIdentityCredentials", body)
        elif existing[name]["subject"] != subject:
            rest("patch", f"{url}/federatedIdentityCredentials/{existing[name]['id']}", body)

    providers = rest("post", f"{ARM}/subscriptions/{sub}/providers/Microsoft.BotService"
                             "/listAuthServiceProviders?api-version=2022-09-15")["value"]
    provider = next((p["properties"] for p in providers if p["properties"].get("displayName") == FIC_PROVIDER), None)
    if not provider:
        sys.exit(f"Bot Service provider '{FIC_PROVIDER}' not found.")
    values = {
        "clientid": app_id, "uniqueidentifier": unique_id, "tokenexchangeurl": resource,
        "tenantid": tenant, "loginuri": "https://login.microsoftonline.com", "ismultitenantflowsupported": "false",
    }
    names = [p["name"] for p in provider["parameters"]]
    parameters = [{"key": n, "value": values[n.lower()]} for n in names if n.lower() in values]
    missing = {"clientid", "uniqueidentifier", "tokenexchangeurl", "tenantid"} - {n.lower() for n in names}
    if missing:
        sys.exit(f"Provider parameters changed. Missing {missing}. Provider offers {names}.")
    rest("put", f"{ARM}/subscriptions/{sub}/resourceGroups/{rg}/providers/Microsoft.BotService"
                f"/botServices/{bot_name}/connections/teams-sso?api-version=2022-09-15", {
        "location": "global",
        "properties": {
            "serviceProviderId": provider["id"], "clientId": app_id,
            "scopes": f"openid profile offline_access {resource}/defaultScopes",
            "parameters": parameters,
        },
    })

    az("webapp", "config", "appsettings", "set", "-g", rg, "-n", webapp, "--settings",
       f"CONNECTIONS__SSO__SETTINGS__CLIENTID={app_id}")
    print(f"::set-teamsfx-env SSO_APP_ID={app_id}")
    print(f"Done. A tenant admin must now run: az ad app permission admin-consent --id {app_id}")


if __name__ == "__main__":
    main()
