// Agentic RAG Debug Console - Azure Container Apps
//
// Creates a user-assigned managed identity used for BOTH image pull and Azure
// data-plane access. A user-assigned identity avoids the chicken-and-egg problem
// of a system-assigned identity that cannot pull the image that creates it.
//
// RBAC on Azure AI Search and Azure OpenAI is granted by deploy.ps1, because
// those resources usually live in a different resource group or subscription.

@description('Azure region for the environment.')
param location string = resourceGroup().location

@description('Base name used to derive resource names.')
@minLength(3)
@maxLength(20)
param appName string = 'agentic-rag-console'

@description('Name of an existing Azure Container Registry holding the image.')
param acrName string

@description('Container image, e.g. myacr.azurecr.io/agentic-rag-console:1.')
param image string

@description('Azure AI Search endpoint used to seed the UI. Optional.')
param searchEndpoint string = ''

@description('Knowledge base name used to seed the UI. Optional.')
param knowledgeBaseName string = ''

@description('Knowledge source name used to seed the UI. Optional.')
param knowledgeSourceName string = ''

@description('Azure OpenAI endpoint used to seed the UI. Optional.')
param azureOpenAiEndpoint string = ''

@description('Azure OpenAI chat deployment used for answers. Optional.')
param answerDeployment string = ''

@description('Azure OpenAI deployment used for query planning. Optional.')
param plannerDeployment string = ''

@description('Preview knowledge base name (LLM attached) used for GA vs Preview comparison. Optional.')
param previewKnowledgeBaseName string = ''

@description('Reasoning effort for Preview API Only (messages input). minimal is rejected by the service.')
@allowed([
  'low'
  'medium'
])
param previewReasoningEffort string = 'medium'

@description('Serve results from the bundled sample data instead of Azure AI Search.')
param mockSearch bool = false

@description('Minimum replicas. Keep at 1 to avoid cold starts during a demo.')
param minReplicas int = 1

@description('Optional ingress restriction during setup, before Entra login is enabled.')
param ingressAllowedIp string = ''

var suffix = uniqueString(resourceGroup().id, appName)
var identityName = '${appName}-id'
var envName = '${appName}-env'
var workspaceName = '${appName}-logs-${suffix}'
var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: acrName
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: identityName
  location: location
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: acr
  name: guid(acr.id, identity.id, acrPullRoleId)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: workspaceName
  location: location
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
  }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: envName
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: workspace.properties.customerId
        sharedKey: workspace.listKeys().primarySharedKey
      }
    }
  }
}

resource containerApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: appName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  dependsOn: [
    acrPull
  ]
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
        ipSecurityRestrictions: empty(ingressAllowedIp) ? [] : [
          {
            name: 'deployment-client'
            action: 'Allow'
            ipAddressRange: ingressAllowedIp
          }
        ]
      }
      registries: [
        {
          server: acr.properties.loginServer
          identity: identity.id
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'console'
          image: image
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: [
            // Tells DefaultAzureCredential which user-assigned identity to use.
            {
              name: 'AZURE_CLIENT_ID'
              value: identity.properties.clientId
            }
            {
              name: 'AUTH_MODE'
              value: 'managedIdentity'
            }
            {
              name: 'SEARCH_ENDPOINT'
              value: searchEndpoint
            }
            {
              name: 'KNOWLEDGE_BASE_NAME'
              value: knowledgeBaseName
            }
            {
              name: 'KNOWLEDGE_SOURCE_NAME'
              value: knowledgeSourceName
            }
            {
              name: 'PREVIEW_KNOWLEDGE_BASE_NAME'
              value: previewKnowledgeBaseName
            }
            {
              name: 'PREVIEW_REASONING_EFFORT'
              value: previewReasoningEffort
            }
            {
              name: 'AZURE_OPENAI_ENDPOINT'
              value: azureOpenAiEndpoint
            }
            {
              name: 'AZURE_OPENAI_DEPLOYMENT'
              value: answerDeployment
            }
            {
              name: 'AZURE_OPENAI_PLANNER_DEPLOYMENT'
              value: plannerDeployment
            }
            {
              name: 'MOCK_SEARCH'
              value: string(mockSearch)
            }
          ]
          probes: [
            {
              type: 'Liveness'
              httpGet: {
                path: '/api/health'
                port: 8000
              }
              initialDelaySeconds: 10
              periodSeconds: 30
            }
            {
              type: 'Readiness'
              httpGet: {
                path: '/api/health'
                port: 8000
              }
              initialDelaySeconds: 5
              periodSeconds: 10
            }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: 3
      }
    }
  }
}

output appUrl string = 'https://${containerApp.properties.configuration.ingress.fqdn}'
output principalId string = identity.properties.principalId
output clientId string = identity.properties.clientId
output identityName string = identity.name
