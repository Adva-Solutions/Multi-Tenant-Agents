// Hartman Scholar Agent — Azure infrastructure deployment
// Usage: az deployment group create --template-file main.bicep --resource-group hartman-scholar-rg

@description('Base name for all resources')
param baseName string = 'hartman-scholar'

@description('Azure region for all resources')
param location string = resourceGroup().location

@description('Bot App ID (from Azure Bot registration)')
param botAppId string

@description('LLM provider mode for the app')
param llmProvider string = 'foundry'

@description('Azure AI Foundry resource name for Anthropic deployments')
param foundryResourceName string = ''

@description('Optional Azure AI project endpoint')
param foundryProjectEndpoint string = ''

@description('Claude model ID')
param claudeModel string = 'claude-opus-4-6'

@description('Conversational workflow mode: agentic enables the project registry; legacy is rollback only')
@allowed([
  'agentic'
  'legacy'
])
param workflowMode string = 'agentic'

@description('Optional OpenAI model for conversation fallback')
param openaiModel string = 'gpt-5.5'

@description('Conversation fallback provider used for retryable model failures')
param conversationFallbackProvider string = 'openai'

@description('Conversation fallback model used for retryable model failures')
param conversationFallbackModel string = 'gpt-5.5'

@description('Azure AI Translator document translation endpoint')
param documentTranslationEndpoint string = ''

@description('Azure AI Translator document translation API version')
param documentTranslationApiVersion string = '2024-05-01'

@description('Blob container for source documents staged for translation')
param documentTranslationSourceContainer string = 'translation-source'

@description('Blob container for translated output documents')
param documentTranslationTargetContainer string = 'translation-target'

@description('Microsoft Graph tenant ID')
param graphTenantId string = ''

@description('Microsoft Graph client ID')
param graphClientId string = ''

@description('SharePoint site IDs separated by semicolons')
param graphSiteIds string = ''

@description('Mailbox user ID used to send Graph emails')
param graphMailSenderUserId string = ''

@description('Optional extra recipient for generated DOCX emails')
param docxEmailAdditionalRecipient string = ''

@description('Graph auth mode for the app')
param graphAuthMode string = 'app'

@description('Bot OAuth connection name for delegated Graph access')
param graphOauthConnectionName string = ''

@description('Delegated Graph scopes requested through the bot OAuth connection')
param graphDelegatedScopes string = ''

@description('Enable async DOCX email delivery')
param asyncDocxEmailEnabled bool = true

@description('Allow DOCX email delivery while Graph is in delegated mode')
param delegatedDocxEmailEnabled bool = false

@description('Enable daily manager reports')
param managerReportEnabled bool = false

@description('Manager email address for daily reports')
param managerReportRecipientEmail string = ''

@description('User ID or UPN whose drive stores archived daily reports')
param managerReportArchiveUserId string = ''

@description('Drive folder path for archived daily reports')
param managerReportArchiveFolder string = 'Hartman Scholar Reports/Daily'

@description('UTC hour when the daily report worker may send the prior day report')
param managerReportSendHourUtc int = 5

@description('Enable weekly scholar reports')
param scholarReportEnabled bool = false

@description('Scholar report recipient email')
param scholarReportRecipientEmail string = ''

@description('User ID or UPN whose drive stores archived scholar reports')
param scholarReportArchiveUserId string = ''

@description('Drive folder path for archived scholar reports')
param scholarReportArchiveFolder string = 'Hartman Scholar Reports/Weekly'

@description('UTC hour on Sunday when the scholar report worker may send')
param scholarReportSendHourUtc int = 6

@secure()
@description('Bearer token used to protect scholar report admin endpoints')
param scholarReportAdminToken string = ''

@description('Optional Tavily API key for web source suggestions')
@secure()
param tavilyApiKey string = ''

@description('Maximum candidate web sources returned by source compilation search')
param sourceWebSearchMaxResults int = 5

@description('Tavily source-compilation search depth')
param sourceWebSearchDepth string = 'advanced'

// ── Azure Cosmos DB (serverless — conversation sessions) ──
resource cosmosAccount 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = {
  name: '${baseName}-cosmos'
  location: location
  properties: {
    databaseAccountOfferType: 'Standard'
    capabilities: [{ name: 'EnableServerless' }]
    locations: [{ locationName: location, failoverPriority: 0 }]
  }
}

resource cosmosDatabase 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' = {
  parent: cosmosAccount
  name: 'hartman-scholar'
  properties: { resource: { id: 'hartman-scholar' } }
}

resource sessionsContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: cosmosDatabase
  name: 'sessions'
  properties: {
    resource: {
      id: 'sessions'
      partitionKey: { paths: ['/conversation_id'], kind: 'Hash' }
      defaultTtl: 86400 // 24 hours — sessions auto-expire
    }
  }
}

resource interactionAuditContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: cosmosDatabase
  name: 'interaction-audit'
  properties: {
    resource: {
      id: 'interaction-audit'
      partitionKey: { paths: ['/audit_date'], kind: 'Hash' }
      defaultTtl: 7776000 // 90 days
    }
  }
}

resource managerReportsContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: cosmosDatabase
  name: 'manager-reports'
  properties: {
    resource: {
      id: 'manager-reports'
      partitionKey: { paths: ['/report_date'], kind: 'Hash' }
      defaultTtl: 31536000 // 365 days
    }
  }
}

resource scholarReportsContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: cosmosDatabase
  name: 'scholar-reports'
  properties: {
    resource: {
      id: 'scholar-reports'
      partitionKey: { paths: ['/window_start'], kind: 'Hash' }
      defaultTtl: 31536000 // 365 days
    }
  }
}

// ── Blob Storage (document translation staging) ──
var storageAccountName = take(toLower(replace('${baseName}${uniqueString(resourceGroup().id)}', '-', '')), 24)

resource translationStorage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageAccountName
  location: location
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource translationBlobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: translationStorage
  name: 'default'
}

resource translationSourceContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: translationBlobService
  name: documentTranslationSourceContainer
  properties: {
    publicAccess: 'None'
  }
}

resource translationTargetContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: translationBlobService
  name: documentTranslationTargetContainer
  properties: {
    publicAccess: 'None'
  }
}

// ── App Service (API + CEA bot) ──
resource appServicePlan 'Microsoft.Web/serverfarms@2023-12-01' = {
  name: '${baseName}-plan'
  location: location
  sku: { name: 'B1', tier: 'Basic' }
  kind: 'linux'
  properties: { reserved: true }
}

resource appService 'Microsoft.Web/sites@2023-12-01' = {
  name: '${baseName}-api'
  location: location
  kind: 'app,linux'
  identity: { type: 'SystemAssigned' }
  properties: {
    serverFarmId: appServicePlan.id
    siteConfig: {
      linuxFxVersion: 'PYTHON|3.12'
      appCommandLine: 'uvicorn src.agent.app:app --host 0.0.0.0 --port 8000'
      appSettings: [
        {
          name: 'LLM_PROVIDER'
          value: llmProvider
        }
        {
          name: 'FOUNDRY_RESOURCE_NAME'
          value: foundryResourceName
        }
        {
          name: 'AZURE_AI_PROJECT_ENDPOINT'
          value: foundryProjectEndpoint
        }
        {
          name: 'CLAUDE_MODEL'
          value: claudeModel
        }
        {
          name: 'WORKFLOW_MODE'
          value: workflowMode
        }
        {
          name: 'OPENAI_MODEL'
          value: openaiModel
        }
        {
          name: 'CONVERSATION_FALLBACK_PROVIDER'
          value: conversationFallbackProvider
        }
        {
          name: 'CONVERSATION_FALLBACK_MODEL'
          value: conversationFallbackModel
        }
        {
          name: 'DOCUMENT_TRANSLATION_ENDPOINT'
          value: documentTranslationEndpoint
        }
        {
          name: 'DOCUMENT_TRANSLATION_API_VERSION'
          value: documentTranslationApiVersion
        }
        {
          name: 'DOCUMENT_TRANSLATION_STORAGE_ACCOUNT_URL'
          value: translationStorage.properties.primaryEndpoints.blob
        }
        {
          name: 'DOCUMENT_TRANSLATION_SOURCE_CONTAINER'
          value: translationSourceContainer.name
        }
        {
          name: 'DOCUMENT_TRANSLATION_TARGET_CONTAINER'
          value: translationTargetContainer.name
        }
        {
          name: 'COSMOS_ENDPOINT'
          value: cosmosAccount.properties.documentEndpoint
        }
        {
          name: 'COSMOS_DATABASE'
          value: cosmosDatabase.name
        }
        {
          name: 'COSMOS_SESSIONS_CONTAINER'
          value: sessionsContainer.name
        }
        {
          name: 'GRAPH_TENANT_ID'
          value: graphTenantId
        }
        {
          name: 'GRAPH_CLIENT_ID'
          value: graphClientId
        }
        {
          name: 'GRAPH_SITE_IDS'
          value: graphSiteIds
        }
        {
          name: 'GRAPH_MAIL_SENDER_USER_ID'
          value: graphMailSenderUserId
        }
        {
          name: 'DOCX_EMAIL_ADDITIONAL_RECIPIENT'
          value: docxEmailAdditionalRecipient
        }
        {
          name: 'GRAPH_AUTH_MODE'
          value: graphAuthMode
        }
        {
          name: 'GRAPH_OAUTH_CONNECTION_NAME'
          value: graphOauthConnectionName
        }
        {
          name: 'GRAPH_DELEGATED_SCOPES'
          value: graphDelegatedScopes
        }
        {
          name: 'BOT_APP_ID'
          value: botAppId
        }
        {
          name: 'COSMOS_INTERACTION_AUDIT_CONTAINER'
          value: interactionAuditContainer.name
        }
        {
          name: 'COSMOS_MANAGER_REPORTS_CONTAINER'
          value: managerReportsContainer.name
        }
        {
          name: 'COSMOS_SCHOLAR_REPORTS_CONTAINER'
          value: scholarReportsContainer.name
        }
        {
          name: 'MANAGER_REPORT_ENABLED'
          value: string(managerReportEnabled)
        }
        {
          name: 'MANAGER_REPORT_RECIPIENT_EMAIL'
          value: managerReportRecipientEmail
        }
        {
          name: 'MANAGER_REPORT_ARCHIVE_USER_ID'
          value: managerReportArchiveUserId
        }
        {
          name: 'MANAGER_REPORT_ARCHIVE_FOLDER'
          value: managerReportArchiveFolder
        }
        {
          name: 'MANAGER_REPORT_SEND_HOUR_UTC'
          value: string(managerReportSendHourUtc)
        }
        {
          name: 'SCHOLAR_REPORT_ENABLED'
          value: string(scholarReportEnabled)
        }
        {
          name: 'SCHOLAR_REPORT_RECIPIENT_EMAIL'
          value: scholarReportRecipientEmail
        }
        {
          name: 'SCHOLAR_REPORT_ARCHIVE_USER_ID'
          value: scholarReportArchiveUserId
        }
        {
          name: 'SCHOLAR_REPORT_ARCHIVE_FOLDER'
          value: scholarReportArchiveFolder
        }
        {
          name: 'SCHOLAR_REPORT_SEND_HOUR_UTC'
          value: string(scholarReportSendHourUtc)
        }
        {
          name: 'SCHOLAR_REPORT_ADMIN_TOKEN'
          value: scholarReportAdminToken
        }
        {
          name: 'TAVILY_API_KEY'
          value: tavilyApiKey
        }
        {
          name: 'SOURCE_WEB_SEARCH_MAX_RESULTS'
          value: string(sourceWebSearchMaxResults)
        }
        {
          name: 'SOURCE_WEB_SEARCH_DEPTH'
          value: sourceWebSearchDepth
        }
        {
          name: 'ASYNC_DOCX_EMAIL_ENABLED'
          value: string(asyncDocxEmailEnabled)
        }
        {
          name: 'DELEGATED_DOCX_EMAIL_ENABLED'
          value: string(delegatedDocxEmailEnabled)
        }
        {
          name: 'WEBSITES_PORT'
          value: '8000'
        }
      ]
    }
  }
}

// ── Key Vault (secrets) ──
resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: '${baseName}-kv'
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
  }
}

// ── Azure Bot registration ──
resource bot 'Microsoft.BotService/botServices@2022-09-15' = {
  name: '${baseName}-bot'
  location: 'global'
  kind: 'azurebot'
  sku: { name: 'F0' }
  properties: {
    displayName: 'Reshit Scholar Agent'
    description: 'Scholarly article generation agent for Reshit journal'
    endpoint: 'https://${appService.properties.defaultHostName}/api/messages'
    msaAppId: botAppId
    msaAppType: 'SingleTenant'
    msaAppTenantId: subscription().tenantId
  }
}

// Teams channel for the bot
resource teamsChannel 'Microsoft.BotService/botServices/channels@2022-09-15' = {
  parent: bot
  name: 'MsTeamsChannel'
  location: 'global'
  properties: {
    channelName: 'MsTeamsChannel'
  }
}

// ── Role assignments (Managed Identity → Cosmos DB) ──
// Cosmos DB Data Contributor role for App Service
resource cosmosRoleAssignment 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmosAccount
  name: guid(cosmosAccount.id, appService.id, 'cosmos-data-contributor')
  properties: {
    roleDefinitionId: '${cosmosAccount.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
    principalId: appService.identity.principalId
    scope: cosmosAccount.id
  }
}

resource translationStorageRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(translationStorage.id, appService.id, 'storage-blob-data-contributor')
  scope: translationStorage
  properties: {
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
    )
    principalId: appService.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

// ── Outputs ──
output cosmosEndpoint string = cosmosAccount.properties.documentEndpoint
output apiUrl string = 'https://${appService.properties.defaultHostName}'
output botEndpoint string = 'https://${appService.properties.defaultHostName}/api/messages'
output keyVaultUrl string = keyVault.properties.vaultUri
output appServicePrincipalId string = appService.identity.principalId
output translationStorageAccountUrl string = translationStorage.properties.primaryEndpoints.blob
