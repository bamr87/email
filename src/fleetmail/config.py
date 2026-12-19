"""Settings, read once from the environment. Every variable is in `.env.example`."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# Always answered: loopback (the container's own health check asks there), the
# compose service name and Docker's name for the host.
DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "email", "host.docker.internal")

_DOMAIN = re.compile(r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")


def _listen(value: str, name: str) -> tuple[str, int]:
    """Split `host:port`. The port may be 0 (the system picks one)."""
    host, sep, port = value.rpartition(":")
    if not sep or not host or not port.isdigit():
        raise ValueError(f"{name} must be host:port, got {value!r}")
    return host, int(port)


def _positive(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError(f"{name} must be a positive whole number, got {raw!r}")
    return int(raw)


@dataclass(frozen=True)
class Settings:
    # The domain a bare name gets (`claude` becomes `claude@fleet.test`), the
    # SMTP banner's host name and the domain of generated Message-IDs. `.test`
    # is reserved (RFC 2606), so an address here can never be a real mailbox.
    domain: str = "fleet.test"
    data_dir: Path = Path("data")
    smtp_host: str = "127.0.0.1"
    smtp_port: int = 1025
    http_host: str = "127.0.0.1"
    http_port: int = 8025
    # The sender an API or MCP caller gets when it names none.
    default_sender: str = ""
    max_message_bytes: int = 10 * 1024 * 1024
    max_recipients: int = 100
    # Retention: once the store holds more than this, the oldest are dropped.
    max_messages: int = 5000
    # The longest a wait may block, in seconds.
    max_wait_seconds: int = 300
    # Host names the HTTP side answers to. A request for any other Host is
    # refused, which stops a web page from reading mail through DNS rebinding.
    # EMAIL_ALLOWED_HOSTS adds names to the defaults; ("*",) switches the check off.
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    # The internet door: a second SMTP listener, meant to be reached by other
    # mail servers. Off while `inbound_host` is empty. It takes mail for
    # `inbound_domains` and refuses every other recipient, so it is neither a
    # relay nor a sink for the whole internet's mail.
    inbound_host: str = ""
    inbound_port: int = 0
    inbound_domains: tuple[str, ...] = ()

    @property
    def inbound(self) -> bool:
        return bool(self.inbound_host)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "email.db"

    @property
    def tls_dir(self) -> Path:
        """Where the door's certificate lives: `cert.pem` and `key.pem`."""
        return self.data_dir / "tls"

    @property
    def sender(self) -> str:
        return self.default_sender or f"agent@{self.domain}"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        smtp_host, smtp_port = _listen(env.get("EMAIL_SMTP_LISTEN", "127.0.0.1:1025"), "EMAIL_SMTP_LISTEN")
        http_host, http_port = _listen(env.get("EMAIL_HTTP_LISTEN", "127.0.0.1:8025"), "EMAIL_HTTP_LISTEN")
        extra = [h.strip().lower() for h in env.get("EMAIL_ALLOWED_HOSTS", "").split(",") if h.strip()]
        hosts = ("*",) if "*" in extra else tuple(dict.fromkeys((*DEFAULT_ALLOWED_HOSTS, *extra)))
        domain = env.get("EMAIL_DOMAIN", "").strip().lower() or cls.domain
        door = env.get("EMAIL_INBOUND_LISTEN", "").strip()
        inbound_host, inbound_port = _listen(door, "EMAIL_INBOUND_LISTEN") if door else ("", 0)
        named = [d.strip().lower().rstrip(".") for d in env.get("EMAIL_INBOUND_DOMAINS", "").split(",") if d.strip()]
        inbound_domains = tuple(dict.fromkeys(named or [domain])) if door else ()
        for name in inbound_domains:
            if not _DOMAIN.match(name):
                # No wildcard: a door that took mail for every domain would be a public sink.
                raise ValueError(f"EMAIL_INBOUND_DOMAINS takes domain names such as example.com, got {name!r}")
        return cls(
            domain=domain,
            data_dir=Path(env.get("EMAIL_DATA_DIR", "").strip() or "data"),
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            http_host=http_host,
            http_port=http_port,
            default_sender=env.get("EMAIL_DEFAULT_SENDER", "").strip(),
            max_message_bytes=_positive(env, "EMAIL_MAX_MESSAGE_BYTES", cls.max_message_bytes),
            max_recipients=_positive(env, "EMAIL_MAX_RECIPIENTS", cls.max_recipients),
            max_messages=_positive(env, "EMAIL_MAX_MESSAGES", cls.max_messages),
            max_wait_seconds=_positive(env, "EMAIL_MAX_WAIT_SECONDS", cls.max_wait_seconds),
            allowed_hosts=hosts,
            inbound_host=inbound_host,
            inbound_port=inbound_port,
            inbound_domains=inbound_domains,
        )
