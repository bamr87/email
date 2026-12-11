"""The HTTP side: the JSON API, the web inbox and the MCP endpoint, in one app."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .config import Settings
from .mcp_server import build_mcp
from .message import MailError
from .service import MailService, NotFound
from .smtp import bound_port, door_tls, start_smtp, stop_smtp
from .store import Store

STATIC = Path(__file__).parent / "static"

# The inbox page loads only its own files and talks only to this server.
PAGE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; frame-src 'self'; base-uri 'none'; form-action 'none'"
)
# An email's HTML is someone else's page: no scripts, no network, no access to this origin.
MAIL_CSP = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"


class SendRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    sender: str | None = Field(
        default=None, alias="from", description="Sender address; the server default when omitted."
    )
    to: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    subject: str = ""
    text: str = ""
    html: str | None = None


class ReplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    html: str | None = None
    reply_all: bool = False


class ReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    read: bool = True


def _transport_security(hosts: tuple[str, ...]) -> TransportSecuritySettings:
    if "*" in hosts:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[form for host in hosts for form in (host, f"{host}:*")],
        allowed_origins=[form for host in hosts for form in (f"http://{host}", f"http://{host}:*")],
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    service = MailService(settings, Store(settings.db_path))
    mcp = build_mcp(service)
    mcp_app = mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=_transport_security(settings.allowed_hosts),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        listeners = []
        try:
            listeners.append(await start_smtp(service, settings.smtp_host, settings.smtp_port))
            app.state.smtp_port = bound_port(listeners[0])
            if settings.inbound:
                tls = door_tls(settings)
                door = await start_smtp(
                    service,
                    settings.inbound_host,
                    settings.inbound_port,
                    accept_domains=settings.inbound_domains,
                    tls=tls,
                )
                listeners.append(door)
                app.state.inbound = {
                    "port": bound_port(door),
                    "domains": list(settings.inbound_domains),
                    "starttls": tls is not None,
                }
            # A mounted app's own lifespan never runs, so the MCP session
            # manager is entered here.
            async with mcp.session_manager.run():
                yield
        finally:
            for listener in listeners:
                await stop_smtp(listener)
            service.store.close()

    app = FastAPI(
        title="fleetmail",
        summary="A basic local email server for people and AI agents. It never relays.",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.service = service
    app.state.settings = settings
    app.state.smtp_port = settings.smtp_port
    app.state.inbound = None
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts), www_redirect=False)

    @app.exception_handler(NotFound)
    async def not_found(_request: Request, error: NotFound) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=404)

    @app.exception_handler(MailError)
    async def bad_request(_request: Request, error: MailError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    # -- the server itself ----------------------------------------------------

    @app.get("/healthz", tags=["server"])
    async def healthz() -> dict[str, Any]:
        """Is the server up, and what does it hold."""
        return {
            "status": "ok",
            "version": __version__,
            "domain": settings.domain,
            "smtp_port": app.state.smtp_port,
            "messages": service.store.count(),
            "relay": False,
            # The internet door: null while it is closed (the default).
            "inbound": app.state.inbound,
        }

    # -- mailboxes and messages -----------------------------------------------

    @app.get("/api/mailboxes", tags=["mail"])
    async def mailboxes() -> dict[str, Any]:
        """Every mailbox that holds mail, with its total and unread counts."""
        return {"mailboxes": service.mailboxes()}

    @app.get("/api/messages", tags=["mail"])
    async def list_messages(
        mailbox: str | None = None,
        unread: bool | None = None,
        sender: Annotated[str | None, Query(alias="from")] = None,
        subject: str | None = None,
        q: str | None = None,
        since_id: int | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any]:
        """Message summaries, newest first. `total` counts every match."""
        return service.list(
            mailbox=mailbox, unread=unread, sender=sender, subject=subject, query=q,
            since_id=since_id, limit=limit, offset=offset,
        )  # fmt: skip

    @app.post("/api/messages", status_code=201, tags=["mail"])
    async def send_message(body: SendRequest) -> dict[str, Any]:
        """Send a message. It is delivered to local mailboxes only."""
        return service.send(
            to=body.to, cc=body.cc, bcc=body.bcc, subject=body.subject,
            text=body.text, html=body.html, sender=body.sender,
        )  # fmt: skip

    @app.delete("/api/messages", tags=["mail"])
    async def purge_messages(mailbox: str | None = None, everything: bool = False) -> dict[str, Any]:
        """Delete one mailbox's messages, or every message with `everything=true`."""
        if not mailbox and not everything:
            raise HTTPException(422, "name a mailbox, or pass everything=true to delete all mail")
        return {"deleted": service.purge(mailbox)}

    # Declared before /api/messages/{message_id}, which would otherwise claim "wait".
    @app.get("/api/messages/wait", tags=["mail"])
    async def wait_for_message(
        mailbox: str | None = None,
        sender: Annotated[str | None, Query(alias="from")] = None,
        subject: str | None = None,
        q: str | None = None,
        since_id: int | None = None,
        timeout: Annotated[float, Query(ge=0)] = 30,
        mark_read: bool = False,
    ) -> dict[str, Any]:
        """Block until a matching message exists (long poll). `message` is null on timeout.

        Without `since_id` the oldest unread match is returned at once if there
        is one. The server caps `timeout` at EMAIL_MAX_WAIT_SECONDS.
        """
        found = await service.wait(
            mailbox=mailbox, sender=sender, subject=subject, query=q,
            since_id=since_id, timeout=timeout, mark_read=mark_read,
        )  # fmt: skip
        return {"timed_out": found is None, "message": found}

    @app.get("/api/messages/{message_id}", tags=["mail"])
    async def read_message(message_id: int, mark_read: bool = False) -> dict[str, Any]:
        """One message in full: headers, text, HTML and its attachments' descriptions."""
        return service.get(message_id, mark_read=mark_read)

    @app.post("/api/messages/{message_id}/read", tags=["mail"])
    async def mark_message(message_id: int, body: ReadRequest | None = None) -> dict[str, Any]:
        """Mark a message read (the default) or unread."""
        read = True if body is None else body.read
        service.mark(message_id, read)
        return {"id": message_id, "read": read}

    @app.post("/api/messages/{message_id}/reply", status_code=201, tags=["mail"])
    async def reply_to_message(message_id: int, body: ReplyRequest) -> dict[str, Any]:
        """Reply from the mailbox that received the message, in the same thread."""
        return service.reply(message_id, text=body.text, html=body.html, reply_all=body.reply_all)

    @app.delete("/api/messages/{message_id}", tags=["mail"])
    async def delete_message(message_id: int) -> dict[str, Any]:
        service.delete(message_id)
        return {"id": message_id, "deleted": True}

    @app.get("/api/messages/{message_id}/raw", tags=["mail"])
    async def raw_message(message_id: int) -> Response:
        """The message as it arrived (RFC 5322)."""
        return Response(
            service.raw(message_id),
            media_type="text/plain; charset=utf-8",
            headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": MAIL_CSP},
        )

    @app.get("/api/messages/{message_id}/html", tags=["mail"])
    async def html_body(message_id: int) -> Response:
        """The HTML body, served sandboxed: it cannot run scripts or load anything."""
        html = service.get(message_id)["html"]
        if not html:
            raise HTTPException(404, f"message {message_id} has no HTML body")
        return Response(
            html,
            media_type="text/html; charset=utf-8",
            headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": MAIL_CSP},
        )

    @app.get("/api/messages/{message_id}/attachments/{index}", tags=["mail"])
    async def attachment(message_id: int, index: int) -> Response:
        """One attachment, always as a download."""
        described, content = service.attachment(message_id, index)
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", described.filename).strip("._") or f"attachment-{index + 1}"
        return Response(
            content,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f"attachment; filename=\"{safe}\"; filename*=UTF-8''{quote(described.filename)}",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": MAIL_CSP,
            },
        )

    # -- the web inbox --------------------------------------------------------

    @app.get("/", include_in_schema=False)
    async def inbox() -> FileResponse:
        return FileResponse(
            STATIC / "index.html",
            headers={
                "Content-Security-Policy": PAGE_CSP,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-cache",
            },
        )

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    # Last, because it matches every path: this is what serves /mcp.
    app.mount("/", mcp_app)
    return app
