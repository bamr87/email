# infra — a host on Azure for the internet door

> Bicep for the one thing the server needs from a cloud: a small machine that other mail servers can reach on port 25. `deploy.sh` shows what would change and changes Azure only when told to.

The server runs anywhere Docker does. This directory is for the case the README calls "a host with a public IPv4 address that the internet can reach on port 25": it creates that host on Azure, puts the server on it with the [internet door](../README.md#receive-mail-from-the-internet) open, and tells you the two DNS records to add. [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) has the picture: what is created, what reaches it, and how a message gets from a sender to an agent.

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

Receiving mail costs nothing more: Azure does not charge for incoming traffic. The budget in `azure/parameters.json` is $25, so a warning means something is wrong. Stopping the machine does not stop the address and the disk from costing; `--destroy` does.

## Deploy

You need the [Azure CLI](https://aka.ms/azcli) signed in (`az login`) to the subscription that will pay, an SSH key (`~/.ssh/id_ed25519.pub`), and `python3` and `dig`, which macOS has. The Azure CLI fetches the Bicep compiler itself.

1. **Read the plan.** It changes nothing.

   ```bash
   infra/deploy.sh
   ```

   It compiles the Bicep, asks Azure what deploying it would change (a what-if), and prints the answer. On a subscription with no host it ends `Resource changes: 7 to create`, then the address SSH would be allowed from, which should be yours.

2. **Deploy what the plan showed, and start the server.**

   ```bash
   infra/deploy.sh --apply
   ```

   About ten minutes on a new host: Azure creates the resources in two or three, then the script waits for the machine's first boot to install Docker, builds the server's image there and starts it. It ends by printing the host's address and the DNS records. `--ref` names a branch, tag or commit other than `main`.

3. **Add the two DNS records** where the domain's DNS is hosted:

   | Type | Name | Value |
   | --- | --- | --- |
   | `A` | `mail` | the host's address |
   | `MX` | `@` | `mail.<your domain>`, priority `10` |

4. **Check the door**: does it answer, is it shut to other domains, does DNS point at it.

   ```bash
   infra/deploy.sh --check
   ```

5. **Send a message** to any name at the domain from an outside account, and read it:

   ```bash
   infra/deploy.sh --tunnel   # the host's inbox on http://127.0.0.1:8025/ while it runs
   ```

   With the tunnel open the host looks like a local server: the web inbox is at `http://127.0.0.1:8025/`, and an agent connects to `http://127.0.0.1:8025/mcp`, which is what this repository's `.mcp.json` already names. Stop a local server first, or set `EMAIL_TUNNEL_PORT` to another port.

## Change it

- **The server's settings** are [`server.env`](server.env): the domain whose mail the host takes, and the retention limit. Edit it, then `infra/deploy.sh --update`.
- **The server's version**: `infra/deploy.sh --update` puts the newest `main` on the host and rebuilds; `--ref` names another branch, tag or commit. The mail store is a Docker volume and survives.
- **The machine's size or the budget** is [`azure/parameters.json`](azure/parameters.json): edit it, plan, read the plan, apply. Azure restarts a machine to resize it. A budget of `0` declares none.
- **Your own address changed** and SSH no longer answers: `infra/deploy.sh`, then `--apply`. The plan shows one firewall rule changing. `EMAIL_SSH_FROM` names a range by hand.
- **Remove everything**: delete the domain's `MX` record and the `mail` record first, then `infra/deploy.sh --destroy`, read what it lists, and `infra/deploy.sh --apply`. The order matters: the address goes back to Azure, and whoever is given it next would receive mail still pointed at it. The stored mail goes with the disk.

Three things are fixed when the machine is created, and Azure refuses a deployment that would change them on a machine that exists: the region, the login key, and [`cloud-init.yml`](cloud-init.yml). To change one, remove everything and deploy again; the address will be a new one, so the `mail` record changes too.

## How it works

`deploy.sh` does two separate things. It deploys [`azure/main.bicep`](azure/main.bicep), and it starts the server on the host over SSH by sending [`host-up.sh`](host-up.sh), which clones this repository at one ref into `/opt/email`, writes `server.env` as its `.env`, and runs `docker compose -f docker-compose.yml -f docker-compose.inbound.yml up -d --build --wait`.

They are separate because Azure does not let a machine's first-boot data change once the machine exists. [`cloud-init.yml`](cloud-init.yml) therefore only prepares the host (Docker, swap, a cap on container logs), and nothing about the server is in it. A new version or a new domain never needs a new machine.

- **`main.bicep` is deployed at the subscription's scope**, so the resource group is declared with everything in it. [`azure/host.bicep`](azure/host.bicep) is the module with the rest.
- **A plan is deployed only as it was read.** The plan saves the compiled template and every parameter value in `~/.local/state/email-infra/` (`EMAIL_INFRA_STATE`). `--apply` deploys those files, and refuses if the Bicep changed after them or if you are signed in to another subscription. It deletes them when it is done.
- **No state file.** Bicep keeps none: Azure is the record. `--update`, `--check` and `--tunnel` ask Azure where the host is each time, so they need `az` signed in.
- **Nothing about you is written here.** The subscription is whichever one `az` is signed in to; the login key and the address SSH is allowed from are read from your machine when the plan is made. A test fails if `parameters.json` ever names them.
- **The template refuses to open SSH to the internet**, whatever script deploys it: `host.bicep` fails the deployment for `*`, `Internet` or a `/0` range.
- **Every resource carries the fleet's labels**: `project`, `component`, `env`, `managed-by` and `source`, the last naming this repository and directory.

## When it goes wrong

- **The deployment stops part-way.** Run `infra/deploy.sh --apply` again: the saved plan is still there, what exists is left as it is and the rest is created. `az deployment operation sub list --name email-prod --query "[?properties.provisioningState=='Failed']"` names what failed.
- **The server does not start.** The machine's first boot is the usual cause: `ssh fleet@<address>`, then `sudo cat /var/log/cloud-init-output.log`. The last start's own output is `/tmp/host-up.log` on the host. When the cause is fixed, `infra/deploy.sh --update` tries again.
- **SSH never answers.** Without SSH, `az vm boot-diagnostics get-boot-log --resource-group rg-email-prod --name vm-email-prod` prints the machine's serial log. If your address changed since the plan, see "Change it".
- **`--check` gets no answer on port 25 from home.** Many home and office networks block outgoing port 25. That does not mean mail servers cannot reach the host: send a real message to find out.

## Not done yet

- **Nothing has been deployed with this.** The plan and Azure's own validation pass against a real subscription, and `host-up.sh` was rehearsed in an Ubuntu 26.04 container; the first real deployment is still to come.
- **OpenTofu.** The fleet's rule (the hub's constitution § 32) is that new infrastructure is OpenTofu behind an interface Google Cloud, AWS and Azure share. This host is Bicep and Azure only, by the maintainer's decision; `AGENTS.md` records the deviation. An OpenTofu version of the same host is in this repository's history (commit `15fc947`).
- **A backup of the mail store.** It lives on the machine's one disk.
