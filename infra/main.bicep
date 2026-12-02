// Bot identity is a user-assigned managed identity. No SingleTenant/MultiTenant bot, no secrets.
@minLength(3)
@maxLength(30)
param baseName string
param location string = resourceGroup().location
param appServiceSku string = 'B1'
param fabricSqlServer string
param fabricSqlDatabase string
@description('Existing Foundry account (AIServices) and project, in this resource group.')
param foundryAccountName string
param foundryProjectName string
param foundryAgentName string = 'fabric-analyst'
@description('"pending" on first run. scripts/setup_identity.py creates the app and sets it.')
param ssoAppId string = 'pending'
@description('direct, oauth, userentra or agentobo. Users can switch with /mode.')
param agentMode string = 'direct'
@description('Set by scripts/setup_mcp.py.')
param mcpAppId string = 'pending'
param agentOboScope string = 'pending'
param tags object = {}

var tenantId = subscription().tenantId
var webAppName = '${baseName}-${uniqueString(resourceGroup().id)}'
var botName = '${baseName}-bot-${uniqueString(resourceGroup().id)}'
var mcpAppName = '${baseName}-mcp-${uniqueString(resourceGroup().id)}'
var foundryUserRoleId = '53ca6127-db72-4b80-b1b0-d745d6d5456d'

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${baseName}-id'
  location: location
  tags: tags
}

resource plan 'Microsoft.Web/serverfarms@2023-12-01' = {
  name: '${baseName}-plan'
  location: location
  tags: tags
  kind: 'linux'
  sku: { name: appServiceSku }
  properties: { reserved: true }
}

resource foundry 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: foundryAccountName
  resource project 'projects' existing = { name: foundryProjectName }
}

resource web 'Microsoft.Web/sites@2023-12-01' = {
  name: webAppName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    siteConfig: {
      linuxFxVersion: 'PYTHON|3.12'
      appCommandLine: 'python app.py'
      alwaysOn: true
      minTlsVersion: '1.2'
      ftpsState: 'Disabled'
      healthCheckPath: '/healthz'
      appSettings: [
        { name: 'SCM_DO_BUILD_DURING_DEPLOYMENT', value: 'true' }
        { name: 'WEBSITES_PORT', value: '8000' }
        { name: 'TENANT_ID', value: tenantId }
        { name: 'BOT_CLIENT_ID', value: identity.properties.clientId }
        { name: 'CONNECTIONS__SERVICE_CONNECTION__SETTINGS__AUTHTYPE', value: 'UserManagedIdentity' }
        { name: 'CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID', value: identity.properties.clientId }
        { name: 'CONNECTIONS__SERVICE_CONNECTION__SETTINGS__TENANTID', value: tenantId }
        { name: 'CONNECTIONS__SSO__SETTINGS__AUTHTYPE', value: 'FederatedCredentials' }
        { name: 'CONNECTIONS__SSO__SETTINGS__CLIENTID', value: ssoAppId }
        { name: 'CONNECTIONS__SSO__SETTINGS__TENANTID', value: tenantId }
        { name: 'CONNECTIONS__SSO__SETTINGS__FEDERATEDCLIENTID', value: identity.properties.clientId }
        { name: 'CONNECTIONSMAP__0__CONNECTION', value: 'SERVICE_CONNECTION' }
        { name: 'CONNECTIONSMAP__0__SERVICEURL', value: '*' }
        { name: 'AGENTAPPLICATION__USERAUTHORIZATION__HANDLERS__SQL__SETTINGS__AZUREBOTOAUTHCONNECTIONNAME', value: 'teams-sso' }
        { name: 'AGENTAPPLICATION__USERAUTHORIZATION__HANDLERS__SQL__SETTINGS__OBOCONNECTIONNAME', value: 'SSO' }
        { name: 'AGENTAPPLICATION__USERAUTHORIZATION__HANDLERS__SQL__SETTINGS__SCOPES', value: 'https://database.windows.net/.default' }
        { name: 'FOUNDRY_PROJECT_ENDPOINT', value: 'https://${foundryAccountName}.services.ai.azure.com/api/projects/${foundryProjectName}' }
        { name: 'FOUNDRY_AGENT_NAME', value: foundryAgentName }
        { name: 'FABRIC_SQL_SERVER', value: fabricSqlServer }
        { name: 'FABRIC_SQL_DATABASE', value: fabricSqlDatabase }
        { name: 'AGENT_MODE', value: agentMode }
        { name: 'AGENT_NAME_OAUTH', value: '${foundryAgentName}-oauth' }
        { name: 'AGENT_NAME_USERENTRA', value: '${foundryAgentName}-userentra' }
        { name: 'AGENT_NAME_AGENTOBO', value: '${foundryAgentName}-agentobo' }
        { name: 'AGENT_OBO_SCOPE', value: agentOboScope }
      ]
    }
  }
}

// MCP server: separate identity, so its OBO rights are separate from the bot's.
resource mcpIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${baseName}-mcp-id'
  location: location
  tags: tags
}

resource mcpWeb 'Microsoft.Web/sites@2023-12-01' = {
  name: mcpAppName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${mcpIdentity.id}': {} }
  }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    siteConfig: {
      linuxFxVersion: 'PYTHON|3.12'
      appCommandLine: 'python mcp_server.py'
      alwaysOn: true
      minTlsVersion: '1.2'
      ftpsState: 'Disabled'
      healthCheckPath: '/healthz'
      appSettings: [
        { name: 'SCM_DO_BUILD_DURING_DEPLOYMENT', value: 'true' }
        { name: 'WEBSITES_PORT', value: '8000' }
        { name: 'TENANT_ID', value: tenantId }
        { name: 'MCP_APP_ID', value: mcpAppId }
        { name: 'MCP_MI_CLIENT_ID', value: mcpIdentity.properties.clientId }
        { name: 'MCP_PUBLIC_URL', value: 'https://${mcpAppName}.azurewebsites.net/mcp' }
        { name: 'FABRIC_SQL_SERVER', value: fabricSqlServer }
        { name: 'FABRIC_SQL_DATABASE', value: fabricSqlDatabase }
      ]
    }
  }
}

resource foundryRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry::project.id, identity.id, foundryUserRoleId)
  scope: foundry::project
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', foundryUserRoleId)
  }
}

resource bot 'Microsoft.BotService/botServices@2022-09-15' = {
  name: botName
  location: 'global'
  tags: tags
  kind: 'azurebot'
  sku: { name: 'F0' }
  properties: {
    displayName: '${baseName}-bot'
    endpoint: 'https://${web.properties.defaultHostName}/api/messages'
    msaAppType: 'UserAssignedMSI'
    msaAppId: identity.properties.clientId
    msaAppTenantId: tenantId
    msaAppMSIResourceId: identity.id
    disableLocalAuth: true
  }
}

resource teamsChannel 'Microsoft.BotService/botServices/channels@2022-09-15' = {
  parent: bot
  name: 'MsTeamsChannel'
  location: 'global'
  properties: {
    channelName: 'MsTeamsChannel'
    properties: { isEnabled: true }
  }
}

output BOT_ID string = identity.properties.clientId
output BOT_NAME string = bot.name
output BOT_MI_PRINCIPAL_ID string = identity.properties.principalId
output TENANT_ID string = tenantId
output WEBAPP_NAME string = web.name
output WEBAPP_RESOURCE_ID string = web.id
output MCP_WEBAPP_NAME string = mcpWeb.name
output MCP_WEBAPP_RESOURCE_ID string = mcpWeb.id
output MCP_URL string = 'https://${mcpWeb.properties.defaultHostName}/mcp'
output MCP_MI_PRINCIPAL_ID string = mcpIdentity.properties.principalId
