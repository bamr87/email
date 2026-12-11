# email

> A basic email server that runs locally in Docker, for people and AI agents: SMTP in, an HTTP API, MCP tools and a web inbox. It never relays.

## What this repo is

One Python service, `fleetmail`, in one container. It accepts mail over SMTP for any address, stores it in SQLite, and serves it to agents (MCP at `/mcp`), scripts (JSON at `/api`) and people (the web inbox at `/`). Delivery is local and final: there is no code path that sends mail to another server, and that is the property everything else leans on.

A change is done when `pytest` passes, `python3 tools/smoke.py` passes against `docker compose up -d --build` (and, for a change to the internet door, `python3 tools/smoke.py --inbound 127.0.0.1:2525` with the override, as CI runs it), and `README.md` says what changed for the person or agent using the server.

## Stack & commands

Python 3.12 or later: aiosmtpd, FastAPI, the MCP Python SDK (`mcp`, v2: `MCPServer`), uvicorn, SQLite from the standard library.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest                                    # everything; binds free ports, needs no Docker
pytest tests/test_mcp.py -q               # one file
pytest tests/test_api.py::test_wait_blocks_until_mail_arrives   # one test
ruff check . && ruff format --check .     # lint and format (config in pyproject.toml)
fleetmail                                 # run from the checkout: SMTP 127.0.0.1:1025, HTTP 127.0.0.1:8025
docker compose up -d --build --wait       # the real thing
python3 tools/smoke.py                    # check a running server from outside (stdlib only)
docker compose down                       # add -v to delete the stored mail
```

## Layout

- `src/fleetmail/service.py` — `MailService`: deliver, send, reply, list, read, wait. SMTP, the API and MCP all go through it; put behaviour here, not in a front door.
- `src/fleetmail/smtp.py` — the aiosmtpd hooks and both listeners: the local sink and the internet door (own domains only, STARTTLS, off by default).
- `src/fleetmail/app.py` — the FastAPI app: API routes, the web inbox, the mounted MCP endpoint, the Host check.
- `src/fleetmail/mcp_server.py` — the MCP tools and the server instructions agents read.
- `src/fleetmail/store.py` — SQLite: one row per delivered copy.
- `src/fleetmail/message.py` — parsing and composing with the standard library `email` package.
- `src/fleetmail/config.py` — settings from `EMAIL_*` variables; `.env.example` lists every one.
- `src/fleetmail/static/` — the web inbox (plain HTML, CSS and JavaScript; no build step).
- `tests/` — pytest, against real sockets and the real ASGI app.
- `tools/smoke.py` — the outside-in check CI runs against the built image.
- `Dockerfile`, `docker-compose.yml` — the image and the one-service stack. `docker-compose.inbound.yml` is the override that opens the internet door.
- `infra/` — a host on Azure the internet door can run on, and `deploy.sh`, which plans by default ([`infra/README.md`](infra/README.md)). `infra/azure/` is the Bicep (`main.bicep` at the subscription's scope, `host.bicep` for what is in the resource group, `parameters.json`); `infra/cloud-init.yml` is the machine's first boot, `infra/host-up.sh` starts the server on it, and `infra/server.env` is the hosted server's settings.
- `docs/ARCHITECTURE.md` — the server's parts, the host on Azure, what can reach it, and how a message and a deployment travel.

## Conventions

- **Never add a relay by default.** Outgoing delivery, if it is ever built, is off unless configured and limited to an allowlist. `/healthz` reports `"relay": false`; tests and the smoke script assert it.
- **The internet door is the only public listener, and it only receives.** It stays off unless `EMAIL_INBOUND_LISTEN` is set, takes mail for `EMAIL_INBOUND_DOMAINS` and nothing else (no wildcard), and shares no code path with sending. The local SMTP listener, the API, MCP and the web inbox have no authentication: they are published on loopback and never anywhere else.
- **Email content is untrusted.** In the web inbox it reaches the page only through `textContent`; HTML bodies and attachments are served with the sandbox policy in `app.py`. In MCP results it is labelled with `UNTRUSTED_NOTICE`. Keep the page free of inline script and style: its Content-Security-Policy forbids them and a test checks.
- **Malformed mail is stored, not refused by a crash.** Nothing in `message.py` may raise on input that arrived over SMTP.
- **A caller's mistake is a `MailError`** (HTTP 422, an MCP `ToolError`, an SMTP 5xx); a missing message is `NotFound`. Any other exception is a bug and is reported as one.
- **The package is not named `email`**: that would shadow the standard library module it depends on.
- **Infrastructure is Bicep, and an agent never deploys it.** `infra/deploy.sh` with no option plans (a what-if) and changes nothing. `--apply`, `--update` and `--destroy` change someone's Azure subscription and what they pay: they are the owner's to run. Every resource carries the fleet's labels, only port 25 is open to the internet (`tests/test_infra.py` holds it, and `host.bicep` fails a deployment that would open SSH to everyone), and no subscription, address or key is written in the repository. A change to the host updates `docs/ARCHITECTURE.md` with it.
- **Dependencies are always latest:** no pins, no ceilings, no committed lockfile.
- **Commits:** Conventional Commits (`feat fix docs style refactor test chore perf ci build`). **Branches:** `feature/`, `fix/`, `docs/`, `refactor/`, `test/` or `chore/` off `main`; open a pull request, never push to `main`.
- **Markdown** is one paragraph per line.
- **Never:** commit secrets or lockfiles, suppress type errors, leave empty exception handlers, or publish any port but the internet door on an interface other than loopback.

## Fleet context

A member of the bamr87 fleet, mounted in the hub as the submodule `projects/email` (registry: `_data/projects.yml` in <https://github.com/bamr87/bamr87>). Commit and push here first; the hub bumps its pointer afterwards. CI calls the hub's shared gate (`standard-ci.yml@v2`) and adds two jobs: one builds the image and runs the smoke script, the other compiles the Bicep. The Python image version in the `Dockerfile` follows the hub's `_data/fleet.yml` `images:`. The hub's governance, release and verification kits have not been seeded here yet.

## Standard deviations

- **The hub's constitution § 32.2 (new workload infrastructure is OpenTofu, deployable to Google Cloud, AWS and Azure through one interface): the host is Bicep, and Azure only.** The maintainer asked for Bicep on 2026-12-11, and it is what the fleet's other Azure deployments use. Recorded here as § 32.4 asks. The parts of § 32.3 that do not depend on the tool are kept: a plan before any change, no apply in CI, the labels, a cost note and a budget. An OpenTofu version of the same host, with an Azure root only, is in this repository's history (commit `15fc947`).
