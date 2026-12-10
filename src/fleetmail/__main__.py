"""`python -m fleetmail` runs the server; `python -m fleetmail healthcheck` probes it."""

from __future__ import annotations

import argparse
import json
import logging
import socket
import sys
import urllib.error
import urllib.request

from . import __version__
from .config import Settings


def _probe_host(host: str) -> str:
    """The address to reach a listener on: a wildcard bind is probed on loopback."""
    return "127.0.0.1" if host in ("0.0.0.0", "::", "") else host


def healthcheck(settings: Settings) -> int:
    """Exit status 0 when both the HTTP side and the SMTP listener answer."""
    url = f"http://{_probe_host(settings.http_host)}:{settings.http_port}/healthz"
    request = urllib.request.Request(url, headers={"Host": f"localhost:{settings.http_port}"})
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            status = json.load(response).get("status")
        with socket.create_connection((_probe_host(settings.smtp_host), settings.smtp_port), timeout=3) as smtp:
            smtp.settimeout(3)
            banner = smtp.recv(256).decode("ascii", errors="replace")
    except (OSError, ValueError, urllib.error.URLError) as error:
        print(f"unhealthy: {error}", file=sys.stderr)
        return 1
    if status != "ok" or not banner.startswith("220"):
        print(f"unhealthy: http status={status!r}, smtp banner={banner.strip()!r}", file=sys.stderr)
        return 1
    print("healthy")
    return 0


class _NoHealthChecks(logging.Filter):
    """Keep the container's own health check (every 15 s) out of the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args  # uvicorn.access: (client, method, path, http version, status)
        return not (isinstance(args, tuple) and len(args) >= 3 and str(args[2]).startswith("/healthz"))


def _quiet_logs() -> None:
    logging.getLogger("uvicorn.access").addFilter(_NoHealthChecks())
    # Per-connection and per-request chatter; warnings and errors still show.
    logging.getLogger("mail.log").setLevel(logging.WARNING)
    logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fleetmail",
        description="A basic local email server for people and AI agents. Settings come from EMAIL_* variables.",
    )
    parser.add_argument("command", nargs="?", choices=("serve", "healthcheck"), default="serve")
    parser.add_argument("--version", action="version", version=f"fleetmail {__version__}")
    args = parser.parse_args(argv)

    try:
        settings = Settings.from_env()
    except ValueError as error:
        parser.error(str(error))

    if args.command == "healthcheck":
        return healthcheck(settings)

    import uvicorn

    from .app import create_app

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("fleetmail").info(
        "fleetmail %s: SMTP on %s:%d, HTTP on %s:%d (web inbox /, API /api, MCP /mcp), domain %s, no relay",
        __version__, settings.smtp_host, settings.smtp_port, settings.http_host, settings.http_port, settings.domain,
    )  # fmt: skip
    _quiet_logs()
    uvicorn.run(
        create_app(settings),
        host=settings.http_host,
        port=settings.http_port,
        log_level="info",
        # A caller blocked in a long wait must not hold a shutdown open.
        timeout_graceful_shutdown=5,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
