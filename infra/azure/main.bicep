// The email server's host on Azure: one small Linux VM that other mail servers
// reach on port 25, and nothing else public (README.md beside this file).
//
// Subscription scope so the resource group is declared too. Everything else is
// in host.bicep, at the resource group's scope. Deployed with ./deploy.sh (a
// what-if by default; --apply to change Azure). CI only builds this file and
// never deploys it.
targetScope = 'subscription'

@description('Region for the resource group and everything in it.')
param location string = 'westus2'

@description('The resource group that holds only this host, so deleting the group ends every cost.')
param resourceGroupName string

@description('The VM\'s resource name and host name. The other resources are named after it.')
param vmName string

@description('The server and its image build fit in 1 GiB of memory with swap; Standard_B1s is the smallest size that has it.')
param vmSize string = 'Standard_B1s'

@description('The login name on the VM. There is no password login.')
param adminUsername string = 'azureuser'

@description('The SSH public key allowed to log in. deploy.sh reads it from the machine it runs on.')
param sshPublicKey string

@description('The address range allowed to reach SSH, as CIDR. Empty: no SSH rule at all, and the VM is reached only through Azure (az vm run-command).')
param sshSource string = ''

param tags object = {
  project: 'email'
  component: 'host'
  env: 'prod'
  'managed-by': 'bicep'
  source: 'bamr87/email infra/azure'
}

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: resourceGroupName
  location: location
  tags: tags
}

module host 'host.bicep' = {
  name: 'host-${vmName}'
  scope: rg
  params: {
    location: location
    vmName: vmName
    vmSize: vmSize
    adminUsername: adminUsername
    sshPublicKey: sshPublicKey
    sshSource: sshSource
    tags: tags
  }
}

output resourceGroupName string = rg.name
output vmName string = vmName
output adminUsername string = adminUsername
output publicAddress string = host.outputs.publicAddress
