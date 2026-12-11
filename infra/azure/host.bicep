// The host itself, at the resource group's scope: a network with one rule
// that matters (port 25 from the internet), one fixed public address, and one
// VM that installs Docker on first boot. Declared by main.bicep.

param location string
param vmName string
param vmSize string
param adminUsername string
param sshPublicKey string
param sshSource string
param tags object

// Mail servers connect here. This is the only port the internet reaches.
var smtpRule = {
  name: 'smtp-from-internet'
  properties: {
    description: 'Other mail servers deliver to the internet door.'
    protocol: 'Tcp'
    sourceAddressPrefix: 'Internet'
    sourcePortRange: '*'
    destinationAddressPrefix: '*'
    destinationPortRange: '25'
    access: 'Allow'
    priority: 100
    direction: 'Inbound'
  }
}

// The API, MCP and the web inbox have no authentication and stay on the VM's
// loopback. They are read through an SSH tunnel, from this one address range.
var sshRule = {
  name: 'ssh-from-operator'
  properties: {
    description: 'SSH, and the tunnel to the inbox, from the operator only.'
    protocol: 'Tcp'
    sourceAddressPrefix: sshSource
    sourcePortRange: '*'
    destinationAddressPrefix: '*'
    destinationPortRange: '22'
    access: 'Allow'
    priority: 110
    direction: 'Inbound'
  }
}

resource nsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: '${vmName}-nsg'
  location: location
  tags: tags
  properties: {
    securityRules: empty(sshSource) ? [smtpRule] : [smtpRule, sshRule]
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: '${vmName}-vnet'
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: ['10.25.0.0/24']
    }
    subnets: [
      {
        name: 'host'
        properties: {
          addressPrefix: '10.25.0.0/24'
          networkSecurityGroup: {
            id: nsg.id
          }
        }
      }
    ]
  }
}

// Static, because the domain's DNS records name it.
resource address 'Microsoft.Network/publicIPAddresses@2024-05-01' = {
  name: '${vmName}-ip'
  location: location
  tags: tags
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
    publicIPAddressVersion: 'IPv4'
  }
}

resource nic 'Microsoft.Network/networkInterfaces@2024-05-01' = {
  name: '${vmName}-nic'
  location: location
  tags: tags
  properties: {
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          privateIPAllocationMethod: 'Dynamic'
          subnet: {
            id: vnet.properties.subnets[0].id
          }
          publicIPAddress: {
            id: address.id
          }
        }
      }
    ]
  }
}

resource vm 'Microsoft.Compute/virtualMachines@2024-11-01' = {
  name: vmName
  location: location
  tags: tags
  properties: {
    hardwareProfile: {
      vmSize: vmSize
    }
    storageProfile: {
      // The newest Ubuntu LTS, as the fleet's runners use.
      imageReference: {
        publisher: 'Canonical'
        offer: 'ubuntu-26_04-lts'
        sku: 'server'
        version: 'latest'
      }
      osDisk: {
        name: '${vmName}-disk'
        createOption: 'FromImage'
        deleteOption: 'Delete'
        managedDisk: {
          storageAccountType: 'StandardSSD_LRS'
        }
      }
    }
    osProfile: {
      computerName: vmName
      adminUsername: adminUsername
      // First boot only prepares the host. Azure does not let this value change
      // on a VM that exists, so nothing about the server itself (its version,
      // its domain) is in it: deploy.sh puts the server there afterwards.
      customData: loadFileAsBase64('cloud-init.yml')
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: {
          publicKeys: [
            {
              path: '/home/${adminUsername}/.ssh/authorized_keys'
              keyData: sshPublicKey
            }
          ]
        }
      }
    }
    securityProfile: {
      securityType: 'TrustedLaunch'
      uefiSettings: {
        secureBootEnabled: true
        vTpmEnabled: true
      }
    }
    networkProfile: {
      networkInterfaces: [
        {
          id: nic.id
          properties: {
            deleteOption: 'Delete'
          }
        }
      ]
    }
    diagnosticsProfile: {
      // The serial log, kept by Azure at no charge: how a failed first boot is read.
      bootDiagnostics: {
        enabled: true
      }
    }
  }
}

output publicAddress string = address.properties.ipAddress
