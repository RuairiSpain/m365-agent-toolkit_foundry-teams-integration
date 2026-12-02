# Teams → Foundry agent → Fabric SQL (OBO), with a managed identity bot

MVP. Python. Built with the Microsoft 365 Agents SDK and deployed with the Microsoft 365 Agents Toolkit.

Experimental MCP modes, where the Foundry agent calls Fabric itself: see [MCP_EXPERIMENTS.md](MCP_EXPERIMENTS.md).
The rest of this page describes the default `direct` mode.

## Flow

```
Teams user
  │ SSO
Azure Bot (UserAssignedMSI) ── OAuth connection "teams-sso" ── SSO app registration (no secret)
  │
Proxy on App Service (user-assigned managed identity)
  ├─ OBO: user token → https://database.windows.net/ (assertion = managed identity)
  ├─ managed identity → Foundry prompt agent "fabric-analyst"
  └─ runs the agent's function calls on the Fabric SQL endpoint as the user
```

The Foundry agent decides what to query. The proxy executes it with the user's token.
The token never goes to Foundry or the model. No Fabric data agent is used.

## Identities

| Identity | Used for |
|---|---|
| User-assigned managed identity | Bot identity, calling Foundry, proving the SSO app during OBO |
| SSO app registration (single tenant) | User sign-in and delegated Azure SQL permission |
| Teams user | Fabric SQL queries |

## Policy: no SingleTenant bot types

- The bot is `msaAppType: UserAssignedMSI`. No client secrets or certificates. `disableLocalAuth: true`.
- There is still a **single-tenant app registration** for user sign-in. It is not a bot type. OBO needs it, because a managed identity cannot do OBO itself.
- I have not seen your policy definition. Check that it only targets `Microsoft.BotService/botServices`. Validate before deploying:

```
az deployment group validate -g <rg> -f infra/main.bicep -p baseName=fabricanalyst \
  fabricSqlServer=<server> fabricSqlDatabase=<db> foundryAccountName=<acct> foundryProjectName=<proj>
```

A deny policy shows up here. Audit-only policies do not, so also check compliance after deployment.

## Prerequisites

- Python 3.12+, Azure CLI, Agents Toolkit (VS Code extension, or `npm i -g @microsoft/m365agentstoolkit-cli`).
- Existing Foundry account and project **in the target resource group**, with a model deployment.
- Rights: Owner (or Contributor plus RBAC Administrator) on the resource group; create app registrations; a tenant admin for consent.
- Fabric: warehouse, lakehouse SQL endpoint or SQL database. Users need access to the item and `SELECT` on the data.
- Teams: custom app upload allowed.

## Deploy

1. Fill in `env/.env.dev`. Get the server and database names from the Fabric item's SQL connection string.
2. Create the agent (needs Foundry User on the project):
   ```
   python -m venv .venv && . .venv/bin/activate && pip install -r src/requirements.txt
   az login
   export FOUNDRY_PROJECT_ENDPOINT=https://<acct>.services.ai.azure.com/api/projects/<proj>
   export FOUNDRY_AGENT_NAME=fabric-analyst FOUNDRY_MODEL=<deployment>
   python scripts/create_agent.py
   ```
3. `atk auth login azure && atk auth login m365`
4. `atk provision --env dev` (Bicep, then SSO app, federated credentials, OAuth connection, Teams package).
5. Admin consent, using the ID printed in step 4: `az ad app permission admin-consent --id <SSO_APP_ID>`
6. `atk deploy --env dev`
7. In Teams, upload `appPackage/build/appPackage.dev.zip` (Apps → Manage your apps → Upload an app). Then chat 1:1.

## Prove that OBO works

- Edit and run `sql/rls_example.sql`.
- Ask "show me total sales" as two different users. Each should see only their rows.
- Do not test with workspace Admins as your only users. Check their effective permissions first.

## Local testing

- `pytest tests` (needs `pip install pytest`).
- `python scripts/local_chat.py` runs agent plus Fabric with your `az login` identity. Set `FABRIC_SQL_SERVER` and `FABRIC_SQL_DATABASE` too.
- Teams cannot be tested locally. A managed identity only exists on Azure.

## Verified and not verified

Verified offline: 44 tests, including SDK routing with a faked Bot Service and faked OBO; Bicep build; Toolkit YAML schema and Teams manifest validation.

**Not verified: nothing has been deployed.** Watch these on first run:

- `scripts/setup_identity.py` against real Entra and Bot Service, including the OAuth connection parameters.
- Teams silent SSO and the real OBO exchange. Use "Test Connection" on the bot's `teams-sso` setting first.
- The SQL driver loading on App Service. If `/healthz` fails, check the log stream.
- Tenant policies on app ID URIs or federated credentials.
- Sovereign or regional Bot Service endpoints. This assumes public cloud, global.

## MVP limits

- In-memory state: one instance, lost on restart.
- 1:1 chat only, so one user's rows are not posted to a group.
- Query results are sent to the model and stored in Foundry conversations. Project members may be able to read them. Review this with the data owner.
- The SQL guard allows a single SELECT and caps rows. It is a second line of defence. Fabric permissions, RLS and CLS are the real control.
- Public endpoints. No private networking, rate limiting or evaluation.
- Long queries can exceed the Bot Service request timeout. Move to proactive replies for production.
- Not published to Microsoft 365 Copilot.
