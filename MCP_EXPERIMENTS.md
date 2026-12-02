# MCP experiments: three ways to pass the user's identity

The `direct` mode (proxy runs the SQL) is unchanged and is the default. Three more modes move the
Fabric tools into an MCP server (`src/mcp_server.py`) that the Foundry agent calls itself.

```
Teams → proxy ──(token for the user)──► Foundry agent ──► MCP server ──OBO──► Fabric SQL
```

All three use the same MCP server and the same OBO to SQL (managed identity, no secret).
Each has its own Foundry connection and agent. Only identity delivery differs.

| Mode | Proxy calls Foundry with | Foundry connection | Secret | User prompt | Status |
|---|---|---|---|---|---|
| `oauth` | user token for `ai.azure.com` | `OAuth2`, your app | **Yes**, client secret in the connection | Consent link, once | Documented route |
| `userentra` | user token for `ai.azure.com` | `UserEntraToken` | No | None expected | Doubtful for custom MCP |
| `agentobo` | user token for the agent blueprint | `AgentOnBehalfOfUser` | No | None expected with admin consent | Preview |

What the sources say:

- Microsoft Learn does not list custom MCP servers as supported by `UserEntraToken`, and points to `AgentOnBehalfOfUser`.
  A Microsoft skills repo shows `UserEntraToken` for generic MCP. A third-party blog says it does not work. Try it and see.
- The same blog got `AgentOnBehalfOfUser` working with a **toolbox and a hosted agent**. This repo uses a **prompt agent with a direct MCP tool**. That combination is unproven.
- It also reports that conversations do not work with `AgentBlueprint`. All MCP modes here use `previous_response_id`.

## Run

1. Upgrading from `main`: copy the new lines from `env/.env.dev` into your filled-in file, and set `FOUNDRY_MODEL`.
2. `atk provision --env dev` then `atk deploy --env dev`. This adds a second web app for the MCP server. Re-upload the Teams package for the `/mode` command.
3. Set up the modes you want. Run as someone who can manage app registrations, Foundry connections and agents:
   ```
   python scripts/setup_mcp.py --mode userentra --grant-consent
   python scripts/setup_mcp.py --mode agentobo --grant-consent
   python scripts/setup_mcp.py --mode oauth --grant-consent --allow-secret
   ```
   `--grant-consent` gives **tenant-wide** admin consent for the scopes it prints. Use a dev tenant if you can.
4. For `oauth` and `userentra`, give test users a role on the project:
   `az role assignment create --assignee <user-or-group> --role "Foundry Agent Consumer" --scope <project-resource-id>`.
   If you get 403, try `Foundry User`. For `agentobo`, check which role your endpoint asks for in the error.
5. In Teams: `/mode userentra`, then `who are you acting as?`, then a data question. `/mode` shows the current mode.

## Compare results

| Check | Where | Pass |
|---|---|---|
| Foundry accepts the proxy's token | Chat reply | No `Mode '...' failed` message |
| Token reaches the MCP server | MCP web app log stream | `Accepted token claims=...` |
| User identity preserved | `whoami` | `oid` is the Teams user; `sql_user` is their UPN |
| Per-user data | `sql/rls_example.sql` with two users | Each sees only their rows |

Record `aud`, `azp`, `scp` and `idtyp` from `whoami` for each mode.
A `Rejected token` log line shows the claims Foundry actually sent. That is the most useful clue if a mode fails.
No log line at all means Foundry never sent the call.

## Cautions

- `oauth` creates a client secret (1 year). Check your policy. Delete the `-foundry-client` app and the `fabric-mcp-oauth` connection afterwards. Rerunning replaces the secret.
- The MCP endpoint is public. It rejects anything without a valid delegated token for its own app.
- MCP tools run without approval prompts. The tools are read-only.
- MCP modes show raw error text in chat to help the experiment. Remove that before production.
- Foundry Agent Service handles the user's token or consent in these modes. In `direct` mode no user's SQL token leaves your proxy.
- `userentra` is reported as unsupported for agents **published** to Teams. Here the proxy calls the agent, which is a different path.

## Not verified

44 offline tests cover token validation, MCP over HTTP with a faked OBO, request shapes and mode switching.
Nothing has run against Entra, Foundry or Fabric. The connection bodies, consent grants, blueprint patch and
redirect URL handling in `scripts/setup_mcp.py` are built from documentation and are the likeliest to need fixes.

## Sources

- https://learn.microsoft.com/azure/foundry/agents/how-to/mcp-authentication
- https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/configure-user-delegation
- https://learn.microsoft.com/zh-cn/azure/foundry/agents/how-to/configure-agent-endpoint-authorization
- https://github.com/microsoft/GitHub-Copilot-for-Azure/blob/main/plugins/azure-skills/skills/microsoft-foundry/foundry-agent/create/references/foundry-tool-catalog.md
- https://tsmatz.wordpress.com/2026/08/18/microsoft-foundry-mcp-obo-authentication-in-toolbox-by-user-entra-token/
