"""Reading and writing RFC 5322 messages with the standard library.

Mail arrives from anywhere, so nothing here may raise on a malformed message:
a header that will not parse is returned as its raw text, and a body in an
unknown charset is decoded with replacement characters.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import policy
from email.errors import MessageError
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime, formataddr, getaddresses, make_msgid, parseaddr
from html.parser import HTMLParser

_ADDRESS = re.compile(r"^[^@\s<>()\[\],;:\\\"\x00-\x1f\x7f]+@[^@\s<>()\[\],;:\\\"\x00-\x1f\x7f]+$")
_LOCAL_PART = re.compile(r"^[^@\s<>()\[\],;:\\\"\x00-\x1f\x7f]+$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class MailError(ValueError):
    """A caller asked for something this server cannot do: say so, do not crash."""


def normalize_address(value: str, domain: str) -> tuple[str, str]:
    """Return `(display name, address)` for one address a caller typed.

    Accepts `a@b`, `Name <a@b>` and a bare `name`, which gets `domain`. The
    address comes back lower-cased: it is the key of a mailbox.
    """
    if not isinstance(value, str) or not value.strip():
        raise MailError("an email address is required")
    if "\r" in value or "\n" in value:
        raise MailError(f"not an email address: {value!r}")
    stripped = value.strip()
    # Only the `Name <a@b>` form goes through the header parser: it joins the
    # words of anything else ("Claude Code" would become "ClaudeCode").
    name, address = parseaddr(stripped) if "<" in stripped else ("", stripped)
    address = address.strip()
    if address and "@" not in address and _LOCAL_PART.match(address):
        address = f"{address}@{domain}"
    if not _ADDRESS.match(address):
        raise MailError(f"not an email address: {value!r}")
    return name.strip(), address.lower()


def envelope_address(value: str) -> str:
    """The mailbox key for an address an SMTP client gave, or "" if it is not one."""
    address = (value or "").strip().strip("<>").strip()
    return address.lower() if _ADDRESS.match(address) else ""


class _TextExtractor(HTMLParser):
    """The readable text of an HTML body: no tags, no script or style."""

    _SKIP = {"script", "style", "head", "title"}
    _BREAK = {"p", "br", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BREAK:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1
        elif tag in self._BREAK:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self._parts.append(data)

    def text(self) -> str:
        lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in "".join(self._parts).splitlines()]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    return extractor.text()


@dataclass(frozen=True)
class Attachment:
    index: int
    filename: str
    content_type: str
    size: int

    def as_dict(self) -> dict[str, object]:
        return {"index": self.index, "filename": self.filename, "content_type": self.content_type, "size": self.size}


@dataclass(frozen=True)
class Parsed:
    subject: str = ""
    from_header: str = ""
    to_header: str = ""
    cc_header: str = ""
    reply_to: str = ""
    date_header: str = ""
    rfc_message_id: str = ""
    in_reply_to: str = ""
    references: str = ""
    text: str = ""
    html: str = ""
    attachments: tuple[Attachment, ...] = field(default_factory=tuple)
    headers: tuple[tuple[str, str], ...] = field(default_factory=tuple)


def _header(message: EmailMessage, name: str) -> str:
    """One header as text. A header the parser rejects comes back raw."""
    try:
        value = message.get(name, "")
        text = "" if value is None else str(value)
    except (ValueError, TypeError, IndexError, KeyError, AttributeError, LookupError):
        text = _raw_header(message, name)
    return _CONTROL.sub("", text.replace("\r", " ").replace("\n", " ")).strip()


def _raw_header(message: EmailMessage, name: str) -> str:
    wanted = name.lower()
    for key, value in message.raw_items():
        if key.lower() == wanted:
            return str(value)
    return ""


def _content(part: EmailMessage) -> str:
    """A text part's content, whatever its declared charset."""
    try:
        content = part.get_content()
        if isinstance(content, str):
            return content
    except (LookupError, ValueError, KeyError, AttributeError, TypeError):
        # An unknown charset or a broken transfer encoding: decode it leniently below.
        content = None
    payload = part.get_payload(decode=True)
    if isinstance(payload, bytes):
        return payload.decode("utf-8", errors="replace")
    return content if isinstance(content, str) else ""


def _body(message: EmailMessage, kind: str) -> str:
    try:
        part = message.get_body(preferencelist=(kind,))
    except (ValueError, TypeError, KeyError, AttributeError, LookupError):
        part = None
    if part is None:
        return ""
    return _content(part).replace("\r\n", "\n")


def _attachment_parts(message: EmailMessage) -> list[EmailMessage]:
    try:
        return list(message.iter_attachments())
    except (ValueError, TypeError, KeyError, AttributeError, LookupError):
        return []


def attachment_bytes(part: EmailMessage) -> bytes:
    payload = part.get_payload(decode=True)
    if isinstance(payload, bytes):
        return payload
    # message/rfc822 and other multipart attachments have no single payload.
    return part.as_bytes()


def parse(raw: bytes) -> EmailMessage:
    return BytesParser(policy=policy.default).parsebytes(raw)


def describe(raw: bytes) -> Parsed:
    """Everything the store and the API need to know about one message."""
    message = parse(raw)
    text = _body(message, "plain")
    html = _body(message, "html")
    if not text and html:
        text = html_to_text(html)
    attachments = []
    for index, part in enumerate(_attachment_parts(message)):
        try:
            filename = part.get_filename() or ""
        except (ValueError, TypeError, KeyError, AttributeError, LookupError):
            filename = ""
        attachments.append(
            Attachment(
                index=index,
                filename=_CONTROL.sub("", str(filename)).strip() or f"attachment-{index + 1}",
                content_type=part.get_content_type(),
                size=len(attachment_bytes(part)),
            )
        )
    headers = tuple((key, _header_value(value)) for key, value in message.raw_items())
    return Parsed(
        subject=_header(message, "Subject"),
        from_header=_header(message, "From"),
        to_header=_header(message, "To"),
        cc_header=_header(message, "Cc"),
        reply_to=_header(message, "Reply-To"),
        date_header=_header(message, "Date"),
        rfc_message_id=_header(message, "Message-ID"),
        in_reply_to=_header(message, "In-Reply-To"),
        references=_header(message, "References"),
        text=text,
        html=html,
        attachments=tuple(attachments),
        headers=headers,
    )


def missing_headers(parsed: Parsed, domain: str) -> bytes:
    """Header lines to put in front of a message that lacks a Message-ID or a Date."""
    lines = []
    if not parsed.rfc_message_id:
        lines.append(f"Message-ID: {make_msgid(domain=domain)}\r\n")
    if not parsed.date_header:
        lines.append(f"Date: {format_datetime(datetime.now(UTC))}\r\n")
    return "".join(lines).encode("ascii")


def _header_value(value: object) -> str:
    return _CONTROL.sub("", str(value).replace("\r", "").replace("\n", " ")).strip()


def attachment(raw: bytes, index: int) -> tuple[Attachment, bytes] | None:
    """One attachment's description and bytes, or None when there is no such index."""
    parts = _attachment_parts(parse(raw))
    if index < 0 or index >= len(parts):
        return None
    described = describe(raw).attachments[index]
    return described, attachment_bytes(parts[index])


def addresses(header_value: str) -> list[str]:
    """The addresses in a From, To or Cc header value, lower-cased."""
    found = []
    for _name, address in getaddresses([header_value]):
        key = envelope_address(address)
        if key and key not in found:
            found.append(key)
    return found


def build(
    *,
    sender: tuple[str, str],
    to: list[tuple[str, str]],
    cc: list[tuple[str, str]],
    subject: str,
    text: str,
    html: str | None,
    domain: str,
    in_reply_to: str = "",
    references: str = "",
) -> EmailMessage:
    """Compose a message. Bcc recipients are in the envelope only, never here."""
    for label, value in (("subject", subject), ("in_reply_to", in_reply_to), ("references", references)):
        if "\r" in value or "\n" in value:
            raise MailError(f"{label} may not contain a line break")
    message = EmailMessage(policy=policy.SMTP)
    try:
        message["From"] = formataddr(sender)
        if to:
            message["To"] = ", ".join(formataddr(pair) for pair in to)
        if cc:
            message["Cc"] = ", ".join(formataddr(pair) for pair in cc)
        message["Subject"] = subject
        message["Date"] = format_datetime(datetime.now(UTC))
        message["Message-ID"] = make_msgid(domain=domain)
        if in_reply_to:
            message["In-Reply-To"] = in_reply_to
        if references:
            message["References"] = references
        message.set_content(text or "")
        if html:
            message.add_alternative(html, subtype="html")
    except (ValueError, MessageError) as error:
        raise MailError(f"could not compose the message: {error}") from error
    return message


def reply_subject(subject: str) -> str:
    return subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()
