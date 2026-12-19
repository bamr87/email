#!/usr/bin/env python3
"""Smoke-test a running server from the outside, the way its users reach it.

    python3 tools/smoke.py [--http http://127.0.0.1:8025] [--smtp 127.0.0.1:1025] [--inbound 127.0.0.1:2525]

Standard library only, so it runs anywhere Python does. It sends one message
over SMTP and one through the API, then checks the API, the wait call, the MCP
endpoint and the web inbox all see them. It deletes what it sent. Exit status 0
means every check passed.

Without `--inbound` it also checks that the internet door is closed. With it,
it checks the door at that address instead: encrypted, open to the server's
own domains, shut to every other.
"""

from __future__ import annotations

import argparse
import json
import smtplib
import ssl
import sys
import uuid
from email.message import EmailMessage
from urllib import error, parse, request


class Smoke:
    def __init__(self, http: str, smtp: str, inbound: str | None = None) -> None:
        self.http = http.rstrip("/")
        host, _, port = smtp.rpartition(":")
        self.smtp = (host, int(port))
        host, _, port = (inbound or "").rpartition(":")
        self.inbound = (host, int(port)) if inbound else None
        self.failures = 0
        self.made: list[int] = []

    def call(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        data = None if body is None else json.dumps(body).encode()
        merged = {"Content-Type": "application/json"} if body is not None else {}
        merged.update(headers or {})
        req = request.Request(self.http + path, data=data, method=method, headers=merged)
        try:
            with request.urlopen(req, timeout=30) as response:
                raw = response.read()
                return response.status, dict(response.headers), raw
        except error.HTTPError as failure:
            return failure.code, dict(failure.headers), failure.read()

    def json(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        status, _headers, raw = self.call(method, path, body, headers)
        return status, json.loads(raw or b"null")

    def check(self, name: str, passed: bool, detail: str = "") -> None:
        print(f"{'ok  ' if passed else 'FAIL'}  {name}{'' if passed or not detail else ': ' + detail}")
        if not passed:
            self.failures += 1

    def door(self, health: dict, tag: str) -> None:
        """The internet door, reached the way another mail server reaches it."""
        report = health.get("inbound") or {}
        domains = report.get("domains") or []
        self.check("healthz reports the internet door open", bool(domains), str(health))
        if not domains or self.inbound is None:
            return
        mailbox = f"smoke-{tag}@{domains[0]}"
        with smtplib.SMTP(*self.inbound, timeout=10) as smtp:
            smtp.ehlo("smoke.sender.example")
            offered = smtp.has_extn("starttls")
            self.check("the door offers STARTTLS", offered and report.get("starttls") is True)
            if offered:
                # As a sending mail server does: encrypt, whoever signed the certificate.
                smtp.starttls(context=ssl._create_unverified_context())
                smtp.ehlo("smoke.sender.example")
            smtp.mail("smoke@sender.example")
            ours = smtp.rcpt(mailbox)[0]
            other = smtp.rcpt(f"smoke-{tag}@elsewhere.example")[0]
            self.check("the door takes mail for its own domain", ours == 250, f"code {ours}")
            self.check("and refuses mail for any other", other == 550, f"code {other}")
            stored = smtp.data(f"Subject: door {tag}\r\n\r\nfrom outside\r\n".encode())[0] if ours == 250 else 0
        status, listing = self.json("GET", f"/api/messages?{parse.urlencode({'mailbox': mailbox})}")
        found = (listing or {}).get("messages", [])
        self.check("mail through the door reaches its mailbox", stored == 250 and len(found) == 1, str(listing)[:200])
        if found:
            self.made.append(found[0]["id"])
            _status, _headers, raw = self.call("GET", f"/api/messages/{found[0]['id']}/raw")
            self.check("and is marked as received over TLS", b"with ESMTPS; " in raw[:400], repr(raw[:200]))
        status, elsewhere = self.json("GET", f"/api/messages?{parse.urlencode({'q': f'smoke-{tag}@elsewhere'})}")
        self.check("nothing was stored for the other domain", (elsewhere or {}).get("total") == 0)

    def run(self) -> int:
        tag = uuid.uuid4().hex[:10]
        mailbox = f"smoke-{tag}@fleet.test"

        status, health = self.json("GET", "/healthz")
        self.check("healthz answers ok", status == 200 and health.get("status") == "ok", str(health))
        self.check("the server says it does not relay", health.get("relay") is False)
        if self.inbound is None:
            self.check("the internet door is closed", health.get("inbound") is None, str(health.get("inbound")))
        else:
            self.door(health, tag)

        message = EmailMessage()
        message["From"] = "Smoke Test <smoke@shop.example>"
        message["To"] = mailbox
        message["Subject"] = f"smtp {tag}"
        message.set_content(f"Your code is {tag}.")
        with smtplib.SMTP(*self.smtp, timeout=10) as smtp:
            refused = smtp.send_message(message)
        self.check("SMTP accepts a message", refused == {})

        query = parse.urlencode({"mailbox": mailbox, "subject": "smtp", "timeout": 10})
        status, waited = self.json("GET", f"/api/messages/wait?{query}")
        found = (waited or {}).get("message") or {}
        self.check("the wait call returns it", status == 200 and tag in found.get("text", ""), str(waited)[:200])
        if found:
            self.made.append(found["id"])

        status, sent = self.json(
            "POST", "/api/messages", {"from": "smoke", "to": [mailbox], "subject": f"api {tag}", "text": "second"}
        )
        self.check("the API sends a message", status == 201, str(sent)[:200])
        if status == 201:
            self.made += [copy["id"] for copy in sent["delivered"]]

        status, listing = self.json("GET", f"/api/messages?{parse.urlencode({'mailbox': mailbox})}")
        subjects = [m["subject"] for m in (listing or {}).get("messages", [])]
        self.check("the API lists both, newest first", subjects == [f"api {tag}", f"smtp {tag}"], str(subjects))

        rpc_headers = {"Accept": "application/json, text/event-stream"}
        status, tools = self.json("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, rpc_headers)
        names = {tool["name"] for tool in ((tools or {}).get("result") or {}).get("tools", [])}
        self.check(
            "MCP lists the mail tools", {"send_email", "wait_for_message", "read_message"} <= names, str(tools)[:200]
        )

        if found:
            status, read = self.json(
                "POST",
                "/mcp",
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "read_message", "arguments": {"message_id": found["id"]}}},
                rpc_headers,
            )  # fmt: skip
            structured = ((read or {}).get("result") or {}).get("structuredContent") or {}
            text = (structured.get("message") or {}).get("text", "")
            self.check("an MCP tool reads the SMTP message", tag in text, str(read)[:300])
            self.check("and labels its content untrusted", "untrusted" in structured.get("notice", ""))

        status, headers, page = self.call("GET", "/")
        policy = {k.lower(): v for k, v in headers.items()}.get("content-security-policy", "")
        self.check("the web inbox is served", status == 200 and b"<title>Local email</title>" in page)
        self.check(
            "with a strict content policy", "default-src 'none'" in policy and "unsafe-inline" not in policy, policy
        )

        status, _headers, _body = self.call("GET", "/api/mailboxes", headers={"Host": "evil.example"})
        self.check("an unknown Host is refused", status == 400, f"status {status}")

        for message_id in self.made:
            self.call("DELETE", f"/api/messages/{message_id}")
        status, listing = self.json("GET", f"/api/messages?{parse.urlencode({'mailbox': mailbox})}")
        self.check("the test mail is cleaned up", (listing or {}).get("total") == 0)

        print("\nall checks passed" if not self.failures else f"\n{self.failures} check(s) failed")
        return 1 if self.failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--http", default="http://127.0.0.1:8025", help="base URL of the HTTP side")
    parser.add_argument("--smtp", default="127.0.0.1:1025", help="host:port of the SMTP listener")
    parser.add_argument("--inbound", help="host:port of the internet door; expect it open and check it")
    args = parser.parse_args()
    try:
        return Smoke(args.http, args.smtp, args.inbound).run()
    except (OSError, error.URLError, smtplib.SMTPException) as failure:
        print(f"FAIL  could not reach the server: {failure}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
