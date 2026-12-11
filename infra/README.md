# infra — a host for the internet door

> OpenTofu for the one thing the server needs from a cloud: a small machine that other mail servers can reach on port 25. Today there is one root, Azure. `deploy.sh` plans by default and changes a cloud only when told to.

The server runs anywhere Docker does. This directory is for the case the README calls "a host with a public IPv4 address that the internet can reach on port 25": it creates that host, puts the server on it with the [internet door](../README.md#receive-mail-from-the-internet) open, and tells you the two DNS records to add.

## What it creates

One resource group, `rg-email-prod`, that holds only this host, so removing the group ends every cost.

| Resource | What it is for |
| --- | --- |
| `vm-email-prod` | One Ubuntu LTS machine, `Standard_B1s` (1 vCPU, 1 GiB). SSH keys only, no password login, Trusted Launch. |
| `disk-email-prod` | Its 30 GB disk: the system, Docker, and the mail store. |
| `ip-email-prod` | One fixed public IPv4 address: the value of the domain's `mail` record. |
| `vnet-email-prod`, `nic-email-prod` | Its private network and network card. |
| `nsg-email-prod` | The firewall. Port 25 from the internet, port 22 from one address range (yours), and nothing else. |
| `budget-email-prod` | A monthly budget that emails the subscription's owners at 80% spent and at 100% forecast. It warns; it stops nothing. |

Only the internet door is public. The local SMTP listener, the API, MCP and the web inbox have no authentication, so they stay on the machine's loopback and you read them through an SSH tunnel.

## What it costs

About **$14 a month** at Azure's list prices for `westus2`, read on 2026-12-10, for as long as the resource group exists:

| Item | Price | A month |
| --- | --- | --- |
| The machine, `Standard_B1s` | $0.0104 an hour | $7.59 |
| The fixed public IPv4 address | $0.005 an hour | $3.65 |
| The 30 GB standard SSD disk | $2.40 a month | $2.40 |

Receiving mail costs nothing more: Azure does not charge for incoming traffic. The budget in `azure/prod.tfvars` is $25, so a warning means something is wrong. Stopping the machine does not stop the address and the disk from costing; `--destroy` does.

## Deploy

You need [OpenTofu](https://opentofu.org/docs/intro/install/) (`brew install opentofu`), the [Azure CLI](https://aka.ms/azcli) signed in (`az login`) to the subscription that will pay, and an SSH key (`~/.ssh/id_ed25519.pub`).

```bash
infra/deploy.sh            # the plan: what would be created. Changes nothing.
infra/deploy.sh --apply    # create exactly what that plan showed, then start the server
```

The second command takes about ten minutes on a new host, most of it the machine installing Docker on its first boot. It ends by printing the host's address and the DNS records:

| Type | Name | Value |
| --- | --- | --- |
| `A` | `mail` | the host's address |
| `MX` | `@` | `mail.<your domain>`, priority `10` |

Add them where the domain's DNS is hosted. Then:

```bash
infra/deploy.sh --check    # does the door answer, is it shut to other domains, does DNS point at it
infra/deploy.sh --tunnel   # the host's inbox on http://127.0.0.1:8025/ while it runs
```

With the tunnel open the host looks like a local server: the web inbox is at `http://127.0.0.1:8025/`, and an agent connects to `http://127.0.0.1:8025/mcp`, which is what this repository's `.mcp.json` already names. Stop a local server first, or set `EMAIL_TUNNEL_PORT` to another port.

## Change it

- **The server's settings** are [`server.env`](server.env): the domain whose mail the host takes, and the retention limit. Edit it, then `infra/deploy.sh --update`.
- **The server's version**: `infra/deploy.sh --update` puts the newest `main` on the host and rebuilds; `--ref` names another branch, tag or commit. The mail store is a Docker volume and survives.
- **The machine** (size, region, budget) is [`azure/prod.tfvars`](azure/prod.tfvars): edit it, plan, read the plan, apply.
- **Your own address changed** and SSH no longer answers: `infra/deploy.sh`, then `--apply`. The plan shows one firewall rule changing. `EMAIL_SSH_FROM` names a range by hand.
- **Remove everything**: delete the domain's `MX` record and the `mail` record first, then `infra/deploy.sh --destroy`, read the plan, and `infra/deploy.sh --apply`. The order matters: the address goes back to Azure, and whoever is given it next would receive mail still pointed at it.

## How it works

`deploy.sh` does two separate things. It runs OpenTofu on `azure/`, and it starts the server on the host over SSH by sending [`host-up.sh`](host-up.sh), which clones this repository at one ref into `/opt/email`, writes `server.env` as its `.env`, and runs `docker compose -f docker-compose.yml -f docker-compose.inbound.yml up -d --build --wait`.

They are separate because a cloud does not let a machine's first-boot data change once the machine exists. [`modules/host/cloud-init.yml`](modules/host/cloud-init.yml) therefore only prepares the host (Docker, swap, a cap on container logs), and nothing about the server is in it. A new version or a new domain never needs a new machine.

- **A plan is applied only as it was read.** `--apply` applies the plan the last run saved, and refuses if a module changed after it or if you are signed in to another subscription.
- **State lives outside the checkout**, in `~/.local/state/email-infra/` (`EMAIL_INFRA_STATE`): `azure-prod.tfstate` is OpenTofu's record of what it created. Keep it. Without it OpenTofu no longer knows the host, and the way out is to delete the resource group by hand.
- **The subscription is never written here.** The provider uses whichever one `az` is signed in to.
- **Every resource carries four labels**: `project`, `env`, `managed-by` and `source`, the last naming this repository and directory.

If the server does not start, the machine's first boot is the usual cause: `ssh fleet@<address>`, then `sudo cat /var/log/cloud-init-output.log`. Without SSH, `az vm boot-diagnostics get-boot-log --resource-group rg-email-prod --name vm-email-prod` prints its serial log.

## The interface

Each cloud is a root module beside `azure/`, and every root takes the same variables and gives the same outputs, so `deploy.sh --provider <name>` is the only thing that changes. `tests/test_infra.py` holds every root to it.

| Variable | Meaning |
| --- | --- |
| `environment` | `prod` or `dev`: part of every name, and its own state |
| `region` | where everything is created |
| `size` | the machine's size |
| `ssh_public_key` | the key allowed to log in |
| `ssh_source` | the address range allowed to reach SSH |
| `budget_usd` | the monthly amount at which the account's owners are warned; `0` for none |

| Output | Meaning |
| --- | --- |
| `public_address` | the address mail servers connect to |
| `admin_username` | the login name on the machine |
| `name` | the machine's name |

[`modules/host/`](modules/host/) is the half that is the same on every cloud: the name, the labels and the first-boot document. A new root declares its own network, address and machine around it, and adds its sign-in to `deploy.sh`.

## Not done yet

- **Google Cloud and AWS roots.** The fleet's rule is that a workload deploys to all three clouds through one interface. Only Azure is written and has been planned against a real account.
- **Remote state with locking.** State is a local file, as above. One person deploying from one machine is safe; two are not.
- **Policy checks in CI.** CI checks the format and validates each root. It does not run tflint or checkov.
