"""The SMTP listener: accept mail for anyone, store it, relay nothing."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiosmtpd.smtp import SMTP

from . import __version__
from . import message as mail
from .service import MailService

log = logging.getLogger("fleetmail.smtp")


class Handler:
    """aiosmtpd hooks. Every recipient is accepted: the server is a sink."""

    def __init__(self, service: MailService) -> None:
        self.service = service

    async def handle_RCPT(  # noqa: N802 - the hook's name is aiosmtpd's
        self, server: Any, session: Any, envelope: Any, address: str, rcpt_options: list[str]
    ) -> str:
        if not mail.envelope_address(address):
            return "553 5.1.3 That is not an address this server can store"
        if len(envelope.rcpt_tos) >= self.service.settings.max_recipients:
            return "452 4.5.3 Too many recipients"
        envelope.rcpt_tos.append(address)
        envelope.rcpt_options.extend(rcpt_options)
        return "250 2.1.5 OK"

    async def handle_DATA(self, server: Any, session: Any, envelope: Any) -> str:  # noqa: N802
        content = envelope.content
        raw = content if isinstance(content, bytes) else str(content or "").encode("utf-8", errors="replace")
        try:
            delivered = self.service.deliver(raw, envelope.mail_from or "", list(envelope.rcpt_tos))
        except ValueError as error:
            return f"554 5.6.0 {error}"
        except Exception:
            # The client must hear a failure, not a dropped connection, and may retry.
            log.exception("could not store a message from %s", envelope.mail_from)
            return "451 4.3.0 Could not store the message; try again"
        return f"250 2.0.0 Stored as {', '.join(str(d['id']) for d in delivered)}"


async def start_smtp(service: MailService, host: str, port: int) -> asyncio.Server:
    """Listen for SMTP on the running loop. Port 0 lets the system pick one."""
    loop = asyncio.get_running_loop()
    settings = service.settings

    def factory() -> SMTP:
        return SMTP(
            Handler(service),
            hostname=settings.domain,
            ident=f"fleetmail {__version__}",
            data_size_limit=settings.max_message_bytes,
            enable_SMTPUTF8=True,
            loop=loop,
        )

    return await loop.create_server(factory, host=host, port=port)


def bound_port(server: asyncio.Server) -> int:
    return int(server.sockets[0].getsockname()[1])


async def stop_smtp(server: asyncio.Server) -> None:
    server.close()
    try:
        # A client that never hangs up must not hold the shutdown open.
        await asyncio.wait_for(server.wait_closed(), 2)
    except TimeoutError:
        log.warning("SMTP clients were still connected at shutdown")
