targetScope = 'subscription'

param resourceGroupName string
param location string = 'japaneast'
param operatorPrincipalId string
param modelName string
param modelVersion string
param modelSku string = 'GlobalStandard'
param modelCapacity int = 50

resource group 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: resourceGroupName
  location: location
}

module backend 'backend.bicep' = {
  scope: group
  params: {
    location: location
    operatorPrincipalId: operatorPrincipalId
    modelName: modelName
    modelVersion: modelVersion
    modelSku: modelSku
    modelCapacity: modelCapacity
  }
}

output searchServiceName string = backend.outputs.searchServiceName
output storageAccountName string = backend.outputs.storageAccountName
output openAiAccountName string = backend.outputs.openAiAccountName
output openAiEndpoint string = backend.outputs.openAiEndpoint
output acrName string = backend.outputs.acrName
output modelDeployment string = backend.outputs.modelDeployment
