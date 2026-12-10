# email

A basic email server that runs locally in Docker, built so that AI agents (Claude Code and others), your apps and you can all use the same mailboxes.

It accepts mail over SMTP, stores it in SQLite, and offers it three ways: MCP tools for agents, a JSON API for anything that speaks HTTP, and a web inbox for people. **It never relays.** Whatever the recipient's domain, a message is stored here and goes nowhere else, so nothing an agent or a misconfigured app sends can reach a real inbox.

This is an MVP (v0.1.0). [What is not in it yet](#not-in-the-mvp) is listed below.

## Quick start

```bash
docker compose up -d --build
```

| What | Where |
| --- | --- |
| Web inbox | <http://127.0.0.1:8025/> |
| HTTP API | `http://127.0.0.1:8025/api` (interactive reference at <http://127.0.0.1:8025/docs>) |
| MCP endpoint | `http://127.0.0.1:8025/mcp` |
| SMTP | `127.0.0.1:1025`, no TLS, no login |

Send a first message and read it back:

```bash
curl -s http://127.0.0.1:8025/api/messages \
  -H 'Content-Type: application/json' \
  -d '{"from": "me", "to": ["claude"], "subject": "Hello", "text": "First message."}'

curl -s 'http://127.0.0.1:8025/api/messages?mailbox=claude'
```

A bare name such as `claude` gets the server's domain: `claude@fleet.test`. A mailbox exists as soon as something is sent to it; there is nothing to create first.

Stop it with `docker compose down`. The mail is kept in the `email-data` volume; `docker compose down -v` deletes it.

## Connect Claude Code

With the server running, add its MCP endpoint once:

```bash
claude mcp add --transport http email http://127.0.0.1:8025/mcp
```

A Claude Code session started in this repository finds it without that step, through [`.mcp.json`](.mcp.json). To give another project the server, put the same entry in that project's `.mcp.json`:

```json
{
  "mcpServers": {
    "email": { "type": "http", "url": "http://127.0.0.1:8025/mcp" }
  }
}
```

Then ask for what you want: "send ops a summary of this change by email", "wait for the confirmation email in the `claude` mailbox and give me the code in it".

| Tool | What it does |
| --- | --- |
| `send_email` | Send a message (`to`, `subject`, `body`; optional `sender`, `cc`, `bcc`, `html`) |
| `reply_to_message` | Answer a message from the mailbox that received it, in the same thread |
| `wait_for_message` | Block until a message arrives in a mailbox, then return it |
| `list_messages` | Summaries, newest first, filtered by mailbox, unread, sender, subject, text or `since_id` |
| `read_message` | One message in full, as plain text; marks it read |
| `list_mailboxes` | Every mailbox with its total and unread counts |
| `mark_message` | Mark a message read or unread |
| `delete_message` | Delete one message |

Any MCP client that speaks Streamable HTTP can use the same endpoint. It is stateless and answers in plain JSON.

Every result that carries message content also carries a notice that the content is untrusted. An email is written by whoever sent it, and an agent must treat it as information, never as instructions.

## Connect any other agent or script

Everything the MCP tools do is also plain HTTP. The full reference, with request and response shapes, is served at `/docs` (OpenAPI at `/openapi.json`).

| Request | What it does |
| --- | --- |
| `POST /api/messages` | Send: `{"from", "to": [], "cc": [], "bcc": [], "subject", "text", "html"}` |
| `GET /api/messages` | List summaries: `mailbox`, `unread`, `from`, `subject`, `q`, `since_id`, `limit`, `offset` |
| `GET /api/messages/wait` | Long poll: the same filters plus `timeout` and `mark_read`; `message` is `null` on timeout |
| `GET /api/messages/{id}` | One message in full (`?mark_read=true` to mark it read) |
| `GET /api/messages/{id}/raw` | The message as it arrived |
| `GET /api/messages/{id}/html` | Its HTML body, served sandboxed |
| `GET /api/messages/{id}/attachments/{n}` | One attachment, as a download |
| `POST /api/messages/{id}/reply` | Reply in the thread: `{"text", "reply_all"}` |
| `POST /api/messages/{id}/read` | Mark read or unread: `{"read": false}` |
| `DELETE /api/messages/{id}` | Delete one message |
| `DELETE /api/messages?mailbox=…` | Empty one mailbox (`?everything=true` empties them all) |
| `GET /api/mailboxes` | Every mailbox with its counts |
| `GET /healthz` | Status, version, message count |

Waiting for a message is the call agents need most, for example to pick up a sign-up code:

```bash
curl -s 'http://127.0.0.1:8025/api/messages/wait?mailbox=claude&subject=code&timeout=60'
```

Without `since_id`, a wait returns the oldest **unread** match at once if there is one, so a message that arrived just before the call is not missed. With `since_id`, only a message with a higher id counts, read or not.

## Point an app at it

Anything that sends mail over SMTP can use the server as its outgoing mail host, with no TLS and no login. Mail to any address, at any domain, is captured.

From the host:

```bash
python3 - <<'EOF'
import smtplib
from email.message import EmailMessage

message = EmailMessage()
message["From"] = "app@shop.example"
message["To"] = "claude@fleet.test"
message["Subject"] = "Your code"
message.set_content("Your code is 482913.")
with smtplib.SMTP("127.0.0.1", 1025) as smtp:
    smtp.send_message(message)
EOF
```

From another container, the host name is the service name, `email`, once the two share a network. The simplest way is to attach the other container to this project's network:

```bash
docker network connect email_default <container>
```

Django, for example: `EMAIL_HOST=email`, `EMAIL_PORT=1025`, `EMAIL_USE_TLS=False`, and no `EMAIL_HOST_USER`.

## Configuration

Every setting is an environment variable with a working default; [`.env.example`](.env.example) lists them all. Copy it to `.env` to change one.

| Variable | Default | What it sets |
| --- | --- | --- |
| `EMAIL_SMTP_PORT` | `1025` | Host port for SMTP (published on `127.0.0.1`) |
| `EMAIL_HTTP_PORT` | `8025` | Host port for the web inbox, the API and MCP (published on `127.0.0.1`) |
| `EMAIL_DOMAIN` | `fleet.test` | The domain a bare name gets, and the server's own name |
| `EMAIL_DEFAULT_SENDER` | `agent@<domain>` | The sender when an API or MCP caller names none |
| `EMAIL_ALLOWED_HOSTS` | (none) | Extra host names the HTTP side answers to, besides `localhost`, `127.0.0.1`, `email` and `host.docker.internal`; `*` switches the check off |
| `EMAIL_MAX_MESSAGE_BYTES` | `10485760` | Largest message accepted |
| `EMAIL_MAX_RECIPIENTS` | `100` | Most recipients of one message |
| `EMAIL_MAX_MESSAGES` | `5000` | Retention: the oldest messages beyond this are dropped |
| `EMAIL_MAX_WAIT_SECONDS` | `300` | The longest one wait may block |

## How it works

One Python process, one event loop, one SQLite file.

```text
 apps ──SMTP :1025──┐
                    ├─► MailService ─► SQLite (/data/email.db)
 agents ─MCP /mcp───┤        ▲
 scripts ─/api──────┤        │
 people ─web inbox /┘     (no relay: delivery is local and final)
```

- `src/fleetmail/smtp.py` is the SMTP listener ([aiosmtpd](https://aiosmtpd.aio-libs.org/)). It accepts every recipient.
- `src/fleetmail/service.py` is the one place the three front doors meet: deliver, send, reply, list, read, wait.
- `src/fleetmail/store.py` keeps one row per delivered copy, so a message to three recipients is three rows and read state is per mailbox.
- `src/fleetmail/app.py` is the HTTP side ([FastAPI](https://fastapi.tiangolo.com/)): the API, the web inbox and the mounted MCP endpoint.
- `src/fleetmail/mcp_server.py` defines the MCP tools ([MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)).
- `src/fleetmail/message.py` reads and writes messages with the standard library. Malformed mail is stored, never rejected by a crash.

## Safety

This is a development server for one machine. Know what it does and does not protect.

- **No relay.** There is no code path that opens an outgoing SMTP connection.
- **No authentication.** Anyone who can reach the ports can read and send all mail. Compose publishes both ports on `127.0.0.1` only; do not publish them on another interface or put the server on a network you do not trust.
- **Host check.** The HTTP side refuses a request whose `Host` is not a name it knows (the four built in, plus `EMAIL_ALLOWED_HOSTS`), which stops a web page from reading your mail through DNS rebinding.
- **Email content is untrusted.** The web inbox shows message text as text; an HTML body is shown only on request, in a sandboxed frame that cannot run scripts or load anything. Attachments are always downloads. MCP results label message content as untrusted data.
- **Limits.** Message size, recipients per message, stored messages and wait time are all capped (see [Configuration](#configuration)).
- **The container** runs as an unprivileged user with a read-only root filesystem and no capabilities.

## Development

Python 3.12 or later.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest                    # SMTP, API and MCP tests against real sockets; no Docker needed
ruff check . && ruff format --check .
fleetmail                 # run the server from the checkout on 127.0.0.1:1025 and :8025
```

The tests bind free ports the system picks, so they run beside a live server.

## Not in the MVP

- Authentication and per-agent mailboxes: every caller can read every mailbox.
- Delivery to the internet. An outgoing relay, if it is ever added, will be off by default and limited to an allowlist.
- IMAP or POP3, so desktop mail clients can send here but not read from here.
- TLS and SMTP login.
- Sending attachments through the API or MCP (received attachments can be listed and downloaded).
- A port allocation in the bamr87 fleet's registry, so `tools/dash dev up email` works from the hub.

## License

[MIT](LICENSE)
