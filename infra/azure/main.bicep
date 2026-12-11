// The email server's host on Azure: one small Linux VM that other mail servers
// reach on port 25, and nothing else public (../README.md is the runbook,
// ../../docs/ARCHITECTURE.md the picture).
//
// Subscription scope so the resource group is declared too. Everything else is
// in host.bicep, at the resource group's scope. Deployed by the account's
// owner with ../deploy.sh (a what-if by default; --apply to change Azure). CI
// only builds this file and never deploys it.
targetScope = 'subscription'

@description('Region for the resource group and everything in it.')
param location string = 'westus2'

@description('The resource group that holds only this host, so deleting the group ends every cost.')
param resourceGroupName string

@description('What every resource is named after: vm-<name>, ip-<name>, nsg-<name> and so on.')
param name string

@description('The server and its image build fit in 1 GiB of memory with swap; Standard_B1s is the smallest size that has it.')
param vmSize string = 'Standard_B1s'

@description('The login name on the VM. There is no password login.')
param adminUsername string = 'fleet'

@description('The SSH public key allowed to log in. deploy.sh reads it from the machine it runs on; it is never written in the repository.')
@minLength(1)
param sshPublicKey string

@description('The address range allowed to reach SSH, as CIDR. deploy.sh gives the public address of the machine it runs on; it is never written in the repository.')
@minLength(1)
param sshSource string

@description('The monthly amount, in US dollars, at which the subscription\'s owners are warned by email. 0: no budget.')
@minValue(0)
param budgetUsd int = 25

@description('The first day of the month the budget counts from. Azure does not let it change once the budget exists, so deploy.sh passes the existing budget\'s date from then on.')
param budgetStartDate string = '${utcNow('yyyy')}-${utcNow('MM')}-01T00:00:00Z'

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
  name: 'host-${name}'
  scope: rg
  params: {
    location: location
    name: name
    vmSize: vmSize
    adminUsername: adminUsername
    sshPublicKey: sshPublicKey
    sshSource: sshSource
    budgetUsd: budgetUsd
    budgetStartDate: budgetStartDate
    tags: tags
  }
}

output resourceGroupName string = rg.name
output vmName string = host.outputs.vmName
output adminUsername string = adminUsername
output publicAddress string = host.outputs.publicAddress
