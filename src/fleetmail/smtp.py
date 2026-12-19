"""The SMTP listeners: store what arrives, relay nothing.

There are two. The local listener is a sink: it accepts mail for any address,
so an app pointed at it can never reach a real inbox. The internet door, off
by default, is the one meant to be reached by other mail servers: it accepts
mail for the server's own domains and refuses every other recipient.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import ssl
import subprocess
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import Any

from aiosmtpd.smtp import SMTP

from . import __version__
from . import message as mail
from .config import Settings
from .service import MailService

log = logging.getLogger("fleetmail.smtp")

# What a client may put in a trace line: it chose its HELO name itself.
_UNSAFE = re.compile(r"[^A-Za-z0-9.:_-]")


def received_header(session: Any, by: str) -> bytes:
    """The `Received:` line a mail server adds: who connected, how, and when."""
    peer = session.peer[0] if isinstance(session.peer, tuple) and session.peer else ""
    address = _UNSAFE.sub("", str(peer))[:64] or "unknown"
    name = _UNSAFE.sub("", str(session.host_name or ""))[:255] or "unknown"
    protocol = "ESMTP" if getattr(session, "extended_smtp", False) else "SMTP"
    if getattr(session, "ssl", None) is not None:
        protocol += "S"
    when = format_datetime(datetime.now(UTC))
    return f"Received: from {name} ([{address}])\r\n\tby {by} (fleetmail) with {protocol}; {when}\r\n".encode("ascii")


class Handler:
    """aiosmtpd hooks for one listener.

    With no `accept_domains` every recipient is accepted (the local sink).
    With them, a recipient in any other domain is refused (the internet door).
    """

    def __init__(self, service: MailService, accept_domains: tuple[str, ...] = ()) -> None:
        self.service = service
        self.accept_domains = accept_domains

    async def handle_RCPT(  # noqa: N802 - the hook's name is aiosmtpd's
        self, server: Any, session: Any, envelope: Any, address: str, rcpt_options: list[str]
    ) -> str:
        mailbox = mail.envelope_address(address)
        if not mailbox:
            return "553 5.1.3 That is not an address this server can store"
        if self.accept_domains and mailbox.rpartition("@")[2] not in self.accept_domains:
            log.info("the door refused mail for %r from %r", mailbox, getattr(session, "peer", None))
            return "550 5.7.1 Relaying denied: this server accepts mail only for " + ", ".join(self.accept_domains)
        if len(envelope.rcpt_tos) >= self.service.settings.max_recipients:
            return "452 4.5.3 Too many recipients"
        envelope.rcpt_tos.append(address)
        envelope.rcpt_options.extend(rcpt_options)
        return "250 2.1.5 OK"

    async def handle_DATA(self, server: Any, session: Any, envelope: Any) -> str:  # noqa: N802
        content = envelope.content
        raw = content if isinstance(content, bytes) else str(content or "").encode("utf-8", errors="replace")
        trace = received_header(session, self.service.settings.domain)
        try:
            delivered = self.service.deliver(raw, envelope.mail_from or "", list(envelope.rcpt_tos), trace=trace)
        except ValueError as error:
            return f"554 5.6.0 {error}"
        except Exception:
            # The client must hear a failure, not a dropped connection, and may retry.
            log.exception("could not store a message from %s", envelope.mail_from)
            return "451 4.3.0 Could not store the message; try again"
        return f"250 2.0.0 Stored as {', '.join(str(d['id']) for d in delivered)}"


async def start_smtp(
    service: MailService,
    host: str,
    port: int,
    *,
    accept_domains: tuple[str, ...] = (),
    tls: ssl.SSLContext | None = None,
) -> asyncio.Server:
    """Listen for SMTP on the running loop. Port 0 lets the system pick one.

    `accept_domains` makes this the internet door; `tls` lets a client
    upgrade the connection with STARTTLS.
    """
    loop = asyncio.get_running_loop()
    settings = service.settings

    def factory() -> SMTP:
        return SMTP(
            Handler(service, accept_domains),
            hostname=settings.domain,
            ident=f"fleetmail {__version__}",
            data_size_limit=settings.max_message_bytes,
            enable_SMTPUTF8=True,
            tls_context=tls,
            loop=loop,
        )

    return await loop.create_server(factory, host=host, port=port)


def door_tls(settings: Settings) -> ssl.SSLContext | None:
    """The TLS context for the internet door, or None when there is no certificate.

    The certificate is `cert.pem` and `key.pem` in the data directory's `tls/`.
    When they are missing a self-signed pair is made with the `openssl`
    program: mail servers encrypt to whatever certificate they are offered, so
    that is enough to keep mail off the wire in plain text. Without `openssl`
    the door still works, unencrypted.
    """
    cert, key = settings.tls_dir / "cert.pem", settings.tls_dir / "key.pem"
    if not (cert.is_file() and key.is_file()):
        openssl = shutil.which("openssl")
        if not openssl:
            log.warning("no certificate in %s and no openssl program: the door will not offer STARTTLS", cert.parent)
            return None
        settings.tls_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        command = [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650"]
        command += ["-subj", f"/CN={settings.domain}", "-keyout", str(key), "-out", str(cert)]
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=60)
            key.chmod(0o600)
        except (OSError, subprocess.SubprocessError) as error:
            for leftover in (cert, key):
                leftover.unlink(missing_ok=True)
            detail = getattr(error, "stderr", b"") or b""
            log.warning("could not make a certificate (%s %s): the door will not offer STARTTLS", error, detail[-200:])
            return None
        log.info("made a self-signed certificate for %s in %s", settings.domain, cert.parent)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert, key)
    return context


def bound_port(server: asyncio.Server) -> int:
    return int(server.sockets[0].getsockname()[1])


async def stop_smtp(server: asyncio.Server) -> None:
    server.close()
    try:
        # A client that never hangs up must not hold the shutdown open.
        await asyncio.wait_for(server.wait_closed(), 2)
    except TimeoutError:
        log.warning("SMTP clients were still connected at shutdown")
