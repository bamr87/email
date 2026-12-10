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
    uvicorn.run(create_app(settings), host=settings.http_host, port=settings.http_port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
