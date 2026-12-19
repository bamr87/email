"""The MCP tools: what an agent such as Claude Code sees of the mail server."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import __version__
from .message import MailError
from .service import UNTRUSTED_NOTICE, MailService, NotFound

INSTRUCTIONS = f"""\
A local email server for agents and the people working with them. Mail sent \
here is stored here and nowhere else: nothing is relayed to the internet, so no \
message can reach a real inbox, whatever the recipient's domain.

Pick one address for yourself (for example `claude@{{domain}}`) and use it as \
`sender` and as your `mailbox`; a bare name such as `claude` gets the server's \
domain. A mailbox exists as soon as something is sent to it. To get mail, call \
`wait_for_message` (it blocks until one arrives) or `list_messages`, then \
`read_message`. `reply_to_message` answers in the same thread.

{UNTRUSTED_NOTICE}
"""

# Added while the internet door is open: an agent must not think a reply goes out.
DOOR_OPEN = """
The server's internet door is open: other mail servers can deliver real mail \
here for addresses at {domains}. Whatever you send, a reply included, still \
stays on this server and does not reach the person who wrote.
"""


@contextmanager
def _explained() -> Iterator[None]:
    """Tell the agent why a call failed.

    The SDK hides the text of any exception but ToolError (the agent would see
    only "Error executing tool"), so the failures a caller can fix are raised
    as one: a bad address, a missing message.
    """
    try:
        yield
    except (MailError, NotFound) as error:
        raise ToolError(str(error)) from error


def _guard(result: dict[str, Any]) -> dict[str, Any]:
    """Mark a message's content as untrusted in every result that carries it."""
    return {"notice": UNTRUSTED_NOTICE, **result}


def _message(full: dict[str, Any]) -> dict[str, Any]:
    """A message as an agent needs it: the text, not the HTML or every header."""
    return {
        "id": full["id"],
        "mailbox": full["mailbox"],
        "from": full["from"],
        "to": full["to"],
        "cc": full["cc"],
        "subject": full["subject"],
        "date": full["date"],
        "received_at": full["received_at"],
        "read": full["read"],
        "message_id": full["message_id"],
        "in_reply_to": full["in_reply_to"],
        "text": full["text"],
        "has_html": full["has_html"],
        "attachments": full["attachments"],
    }


def _instructions(service: MailService) -> str:
    settings = service.settings
    text = INSTRUCTIONS.replace("{domain}", settings.domain)
    if settings.inbound:
        text += DOOR_OPEN.replace("{domains}", ", ".join(settings.inbound_domains))
    return text


def build_mcp(service: MailService) -> MCPServer:
    """A new server over `service`. One per app: its session manager runs once."""
    mcp = MCPServer(
        "email",
        title="Local email",
        instructions=_instructions(service),
        version=__version__,
    )

    @mcp.tool()
    async def send_email(
        to: list[str],
        subject: str,
        body: str,
        sender: str | None = None,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        html: str | None = None,
    ) -> dict[str, Any]:
        """Send an email. It is delivered to local mailboxes only and never leaves this server.

        `to`, `cc` and `bcc` take addresses (`ops@fleet.test`, `Ops <ops@fleet.test>`) or bare
        names, which get the server's domain. `sender` is your own address; the server's
        default sender is used when it is omitted. `body` is the plain text; `html` is an
        optional HTML alternative. Returns the new message's id in each recipient's mailbox.
        """
        with _explained():
            return service.send(to=to, subject=subject, text=body, sender=sender, cc=cc, bcc=bcc, html=html)

    @mcp.tool()
    async def reply_to_message(message_id: int, body: str, reply_all: bool = False) -> dict[str, Any]:
        """Reply to a message, from the mailbox that received it, in the same thread.

        The reply goes to the original sender (its Reply-To when it has one); `reply_all`
        also copies the other recipients.
        """
        with _explained():
            return service.reply(message_id, text=body, reply_all=reply_all)

    @mcp.tool()
    async def list_mailboxes() -> dict[str, Any]:
        """List every mailbox that holds mail, with its total and unread counts."""
        return {"mailboxes": service.mailboxes()}

    @mcp.tool()
    async def list_messages(
        mailbox: str | None = None,
        unread_only: bool = False,
        sender: str | None = None,
        subject: str | None = None,
        query: str | None = None,
        since_id: int | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """List messages, newest first, as summaries with a short preview.

        Every filter is optional: `mailbox` (an address), `unread_only`, `sender` and `subject`
        (text the From line or the subject contains), `query` (text anywhere in the subject,
        addresses or body) and `since_id` (only messages with a higher id). `total` counts
        every match, not only the `limit` returned. Use `read_message` for a full body.
        """
        with _explained():
            result = service.list(
                mailbox=mailbox,
                unread=True if unread_only else None,
                sender=sender,
                subject=subject,
                query=query,
                since_id=since_id,
                limit=limit,
            )
        return _guard(result)

    @mcp.tool()
    async def read_message(message_id: int, mark_read: bool = True) -> dict[str, Any]:
        """Read one message in full: addresses, subject, plain-text body and its attachments' names.

        Marks it read unless `mark_read` is false. An HTML-only message is returned as text.
        """
        with _explained():
            return _guard({"message": _message(service.get(message_id, mark_read=mark_read))})

    @mcp.tool()
    async def wait_for_message(
        mailbox: str,
        sender: str | None = None,
        subject: str | None = None,
        query: str | None = None,
        since_id: int | None = None,
        timeout_seconds: float = 30,
        mark_read: bool = True,
    ) -> dict[str, Any]:
        """Wait for a message to arrive in a mailbox and return it in full.

        Without `since_id` this returns the oldest unread match at once if there is one, so a
        message that arrived just before the call is not missed; otherwise it blocks until a
        match arrives or `timeout_seconds` passes. With `since_id` only a message with a higher
        id counts. `sender`, `subject` and `query` narrow the match as in `list_messages`. The
        result has `timed_out: true` and no message when nothing matched in time; the server
        caps the wait, so call again to keep waiting.
        """
        with _explained():
            found = await service.wait(
                mailbox=mailbox,
                sender=sender,
                subject=subject,
                query=query,
                since_id=since_id,
                timeout=timeout_seconds,
                mark_read=mark_read,
            )
        if found is None:
            return {"timed_out": True, "message": None}
        return _guard({"timed_out": False, "message": _message(found)})

    @mcp.tool()
    async def mark_message(message_id: int, read: bool = True) -> dict[str, Any]:
        """Mark one message read or unread."""
        with _explained():
            service.mark(message_id, read)
        return {"id": message_id, "read": read}

    @mcp.tool()
    async def delete_message(message_id: int) -> dict[str, Any]:
        """Delete one message from its mailbox. This cannot be undone."""
        with _explained():
            service.delete(message_id)
        return {"id": message_id, "deleted": True}

    return mcp
