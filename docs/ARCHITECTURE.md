# Architecture

> What the email server is made of, and how it runs on Azure to receive real mail for `bamr87.com`: what is created there, what can reach it, how a message gets from a sender to an agent, and how a deployment happens. [`infra/README.md`](../infra/README.md) is the runbook; this is the picture behind it.

## The server

One Python process in one container, the same everywhere it runs.

| Part | What it does | Listens on |
| --- | --- | --- |
| The local SMTP listener | Takes mail from apps and agents on the same machine, for any address. | `1025` |
| The internet door | Takes mail from other mail servers, for the server's own domains only. Offers STARTTLS. Off unless switched on. | `2525` in the container, published as the host's port `25` |
| `MailService` | The one place every way in meets: deliver, send, reply, list, read, wait. | |
| The store | One SQLite file, `/data/email.db`, in a Docker volume. | |
| The HTTP side | The JSON API (`/api`), the MCP endpoint agents use (`/mcp`) and the web inbox (`/`). | `8025` |

Two properties shape everything else:

- **It never sends.** There is no code that opens a connection to another mail server. A reply written here is stored here. So the server cannot be used to relay spam, whatever reaches it.
- **Only the internet door is safe to expose.** The local listener and the HTTP side have no authentication: whoever can reach them reads and writes all mail. They are published on the machine's loopback and nowhere else. The door can only add mail for the server's own domains.

## Where it runs

**On a laptop**, `docker compose up` starts the container with both ports on `127.0.0.1` and the door shut. Addresses end in `@fleet.test`, a domain that cannot exist, and nothing arrives from outside. This is how agents use it day to day.

**On Azure**, the same image runs on one small virtual machine with the door open for `bamr87.com`, so a message sent from any real mailbox arrives. The rest of this page is about that.

## The host on Azure

```mermaid
flowchart LR
  sender["Another mail server<br/>Gmail, for one"]
  operator["The operator's machine<br/>deploy.sh, a browser, an agent"]

  subgraph azure["Azure subscription"]
    subgraph rg["Resource group rg-email-prod, westus2"]
      ip["ip-email-prod<br/>fixed public IPv4 address"]
      nsg{"nsg-email-prod<br/>the firewall"}
      budget["budget-email-prod<br/>warns the owners"]
      subgraph vm["vm-email-prod: Ubuntu with Docker"]
        sshd["SSH<br/>port 22"]
        subgraph container["The server's container"]
          door["Internet door<br/>host port 25"]
          service["MailService"]
          store[("SQLite<br/>/data/email.db")]
          http["API, MCP, web inbox<br/>127.0.0.1:8025"]
        end
      end
    end
  end

  sender -- "SMTP, port 25" --> ip
  operator -- "SSH, port 22" --> ip
  ip --> nsg
  nsg -- "25 from anyone" --> door
  nsg -- "22 from the operator only" --> sshd
  door --> service
  http --> service
  service --> store
  sshd -. "tunnel" .-> http
```

Everything is in one resource group that holds nothing else, so deleting the group removes all of it and ends every cost.

| Resource | Why it is there |
| --- | --- |
| `vm-email-prod` | The machine: `Standard_B1s` (1 vCPU, 1 GiB), Ubuntu 26.04 LTS, SSH keys only, Trusted Launch. |
| `disk-email-prod` | Its one 30 GB disk: the system, Docker, and the mail store. |
| `ip-email-prod` | A fixed public IPv4 address. The domain's `mail` record names it, so it must not change. |
| `nsg-email-prod` | The firewall on the machine's subnet. Two rules, below. |
| `vnet-email-prod`, `nic-email-prod` | A private network of its own and the machine's network card. Nothing else is on the network. |
| `budget-email-prod` | A monthly budget of $25 that emails the subscription's owners at 80% spent and at 100% forecast. It warns and stops nothing. |

It costs about $14 a month at list prices; [`infra/README.md`](../infra/README.md#what-it-costs) has the lines.

## What can reach the machine

| From | Port | Allowed | Why |
| --- | --- | --- | --- |
| Anyone | 25 | yes | Other mail servers deliver here. The door refuses every recipient outside its own domains. |
| The operator's address | 22 | yes | SSH: to start the server, and for the tunnel to the inbox. Keys only. |
| Anyone else | 22 | no | |
| Anyone | 8025, 1025, every other port | no | The firewall has no rule for them, and Docker publishes 8025 and 1025 on the machine's loopback only. Either one alone keeps them private. |

The firewall rule for port 22 names one address range, the operator's, read from their machine when the plan is made. The template itself fails a deployment that would open SSH to everyone, because SSH is the way to an inbox that has no login of its own.

Going out, the machine reaches the internet for system updates, GitHub and the image's packages. It cannot send mail: Azure blocks outgoing port 25 on pay-as-you-go subscriptions, and the server has no code that tries.

## A message's path

```mermaid
sequenceDiagram
  participant G as Gmail
  participant D as DNS for bamr87.com
  participant F as The firewall
  participant S as The server
  participant A as An agent
  G->>D: Who takes mail for bamr87.com?
  D-->>G: mail.bamr87.com, at the host's address
  G->>F: Connect to port 25
  F->>S: Allowed
  S-->>G: Ready, and offers encryption
  G->>S: Encrypt, then a message for claude@bamr87.com
  S-->>G: Accepted, or refused if the domain is not its own
  Note over S: Stored in the mailbox claude
  A->>S: wait_for_message, through the tunnel
  S-->>A: The message, labelled as untrusted content
```

Two DNS records make the first step work, wherever the domain's DNS is hosted: `mail.bamr87.com` as an `A` record with the host's address, and an `MX` record for `bamr87.com` that names `mail.bamr87.com`.

Every name at the domain is a mailbox, made when its first message arrives. The sender is not verified: there is no SPF, DKIM or DMARC check, so a message proves nothing about who wrote it. While the host is down, mail waits at the sender, which retries for hours to days.

## A deployment

```mermaid
sequenceDiagram
  participant O as The operator
  participant X as deploy.sh
  participant Z as Azure
  participant V as The machine
  participant H as GitHub
  O->>X: Plan
  X->>Z: What would this compiled template change?
  Z-->>O: 7 to create, and nothing is changed
  O->>X: Apply
  X->>Z: Deploy the template and values the plan saved
  Z->>V: Create it, and first boot installs Docker
  X->>V: Over SSH, run host-up.sh
  V->>H: Fetch this repository at one ref
  Note over V: Build the image and start the server
  V-->>X: Healthy
  X-->>O: The address and the two DNS records
```

There are two layers, changed in different ways.

**The machine** is declared in Bicep: [`infra/azure/main.bicep`](../infra/azure/main.bicep) at the subscription's scope declares the resource group and calls [`host.bicep`](../infra/azure/host.bicep) for everything in it. Its names, size and budget are in [`parameters.json`](../infra/azure/parameters.json). The plan is Azure's own what-if. The apply deploys exactly the compiled template and values that plan saved, and refuses if the Bicep changed after it.

**The server on the machine** is put there afterwards over SSH. Azure does not let a machine's first-boot data change once the machine exists, so [`cloud-init.yml`](../infra/cloud-init.yml) only installs Docker, adds swap and caps container logs. [`host-up.sh`](../infra/host-up.sh) then fetches this repository at one branch, tag or commit, writes [`server.env`](../infra/server.env) as the server's settings, builds the image on the machine and starts it with the door open. A new version, or a new domain, is that second step alone (`infra/deploy.sh --update`) and needs no new machine.

Nobody but the subscription's owner deploys. CI compiles the Bicep and holds no Azure credential. An agent may run the plan and never the apply.

## Where things are kept

| What | Where | What removes it |
| --- | --- | --- |
| The mail | `/data/email.db` in the Docker volume `email-data`, on the machine's disk | Retention (the oldest beyond `EMAIL_MAX_MESSAGES`), or deleting the resource group. An update keeps it. |
| The door's certificate | `tls/` in the same volume: a self-signed pair the server makes on first start | The same |
| The server's settings | `infra/server.env` in this repository, copied to `/etc/email/server.env` and `/opt/email/.env` | Replaced by each update |
| The server's code | `/opt/email` on the machine, a checkout at one ref | Replaced by each update |
| The saved plan | `~/.local/state/email-infra/` on the operator's machine | The apply deletes it |
| What was deployed | Azure: the subscription's deployment named `email-prod` | |

No file anywhere records what exists in Azure: Bicep keeps no state, and the script asks Azure each time. No secret is stored anywhere either: the server has none, and the only credentials are the operator's own Azure sign-in and SSH key, which stay on their machine.

## Choices and their reasons

- **A virtual machine.** The door is a plain TCP listener that needs a fixed public IPv4 address on port 25 and a local disk for SQLite. A small VM gives all three with the fewest parts.
- **Bicep.** It is what the fleet's other Azure deployments use, and the maintainer asked for it here. The fleet's newer rule prefers OpenTofu behind an interface three clouds share; `AGENTS.md` records this host as a deviation from it.
- **The image is built on the machine.** No registry and no credential are needed, at the price of a few minutes and the swap file on a 1 GiB machine.
- **SSH for the inbox.** Publishing the inbox would need authentication the server does not have. A tunnel reuses the one login that already exists.
- **One address range for SSH.** It adds no resource and no cost. The price is that the rule must be deployed again when the operator's address changes.
- **A budget that only warns.** Stopping the machine would not stop the disk and the address from costing, and would hold mail at its senders.

## What it does not do

- **Stay up through a failure.** It is one machine in one zone. Mail is not lost while it is down, because senders retry, but nothing is received.
- **Back up the mail.** The store is on the machine's one disk.
- **Verify senders, or send anything.**
- **Present a certificate a strict sender would accept.** The self-signed pair is enough for mail servers that encrypt when they can and do not check the certificate, which is the common case. A domain that publishes a strict transport policy needs a real certificate for `mail.bamr87.com`.
- **Watch itself.** There is no alert when the server stops. `infra/deploy.sh --check` asks it by hand.
- **Take IPv6.**

## Sharing bamr87.com with the Harness Console

`bamr87.com` is also to be the address of the production Harness Console: the public view that <https://bamr87.github.io/bamr87> shows today, with a sign-in in front of its tools and the services that run and monitor harness activity. That is a separate project and nothing of it is built here. This design leaves it room in four ways.

- **Names.** Mail uses one host name, `mail.bamr87.com`, and the domain's `MX` record. It needs nothing at `bamr87.com` itself or at `www`, which stay free for the console.
- **Resources.** The host has its own resource group, network and budget and shares nothing. The console can be created, changed or removed without touching mail, and the other way round.
- **The inbox.** It is reached through SSH because it has no login. A console with a sign-in could put the inbox, the API and MCP behind it, and that would be the way to open them to more than one person. Until something like that exists they stay on loopback.
- **Sending.** This server never sends, so today nothing legitimate sends as `@bamr87.com`, and DNS could say so. If the console is ever to send mail from the domain, its sender is a different system from this one, and the domain's sender records are decided with it.
