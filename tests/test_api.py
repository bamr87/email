"""The HTTP API and the web inbox, through the real ASGI app."""

from __future__ import annotations

import dataclasses
import smtplib
import threading
import time
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from fleetmail.app import create_app

BASE = "http://localhost:8025"


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings), base_url=BASE) as test_client:
        yield test_client


def _send(client, **overrides):
    body = {"from": "amr@fleet.test", "to": ["claude"], "subject": "Hello", "text": "First message"} | overrides
    response = client.post("/api/messages", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_healthz_reports_the_running_listener(client):
    health = client.get("/healthz").json()
    assert health["status"] == "ok"
    assert health["relay"] is False
    assert health["inbound"] is None  # the internet door is closed by default
    assert health["messages"] == 0
    assert health["smtp_port"] > 0

    # The port it reports is a live SMTP listener that stores what it is given.
    with smtplib.SMTP("127.0.0.1", health["smtp_port"], timeout=5) as smtp:
        smtp.sendmail("app@shop.example", ["claude@fleet.test"], b"Subject: over smtp\r\n\r\nhi\r\n")
    assert client.get("/api/messages", params={"mailbox": "claude"}).json()["messages"][0]["subject"] == "over smtp"


def test_send_list_read_mark_delete(client):
    sent = _send(client)
    message_id = sent["delivered"][0]["id"]
    assert sent["delivered"][0]["mailbox"] == "claude@fleet.test"

    listing = client.get("/api/messages", params={"mailbox": "claude@fleet.test", "unread": "true"}).json()
    assert listing["total"] == 1
    assert listing["messages"][0]["preview"] == "First message"
    assert "raw" not in listing["messages"][0]

    full = client.get(f"/api/messages/{message_id}").json()
    assert full["text"].strip() == "First message"
    assert full["read"] is False
    assert client.get(f"/api/messages/{message_id}", params={"mark_read": "true"}).json()["read"] is True
    assert client.get("/api/mailboxes").json()["mailboxes"][0]["unread"] == 0

    assert client.post(f"/api/messages/{message_id}/read", json={"read": False}).json() == {
        "id": message_id,
        "read": False,
    }
    assert client.post(f"/api/messages/{message_id}/read").json()["read"] is True

    raw = client.get(f"/api/messages/{message_id}/raw")
    assert raw.headers["content-type"].startswith("text/plain")
    assert b"Subject: Hello" in raw.content

    assert client.delete(f"/api/messages/{message_id}").json()["deleted"] is True
    assert client.get(f"/api/messages/{message_id}").status_code == 404
    assert client.delete(f"/api/messages/{message_id}").status_code == 404


def test_reply_and_search(client):
    original = _send(client, subject="Status?", text="Where are we?")["delivered"][0]["id"]
    reply = client.post(f"/api/messages/{original}/reply", json={"text": "All done."})
    assert reply.status_code == 201
    assert reply.json()["subject"] == "Re: Status?"
    assert reply.json()["delivered"][0]["mailbox"] == "amr@fleet.test"
    found = client.get("/api/messages", params={"q": "all done", "from": "claude"}).json()
    assert found["total"] == 1 and found["messages"][0]["mailbox"] == "amr@fleet.test"


def test_bad_requests_are_explained(client):
    assert client.post("/api/messages", json={"to": ["not an address"], "text": "x"}).status_code == 422
    assert "at least one recipient" in client.post("/api/messages", json={"text": "x"}).json()["detail"]
    assert client.post("/api/messages", json={"to": ["a"], "surprise": 1}).status_code == 422
    assert client.post("/api/messages", json={"to": ["a"], "subject": "x\r\nBcc: evil@example.com"}).status_code == 422
    assert client.get("/api/messages/999").json() == {"detail": "no message with id 999"}
    assert client.get("/api/messages", params={"limit": 1000}).status_code == 422
    assert client.delete("/api/messages").status_code == 422
    assert client.get("/api/mailboxes").json() == {"mailboxes": []}


def test_purge_one_mailbox_or_everything(client):
    _send(client, to=["a", "b"])
    _send(client, to=["a"])
    assert client.delete("/api/messages", params={"mailbox": "a"}).json() == {"deleted": 2}
    assert client.delete("/api/messages", params={"everything": "true"}).json() == {"deleted": 1}
    assert client.get("/healthz").json()["messages"] == 0


def test_wait_blocks_until_mail_arrives(client):
    assert client.get("/api/messages/wait", params={"mailbox": "claude", "timeout": 0.05}).json() == {
        "timed_out": True,
        "message": None,
    }

    def later():
        time.sleep(0.2)
        _send(client, subject="Your code", text="482913")

    sender = threading.Thread(target=later)
    started = time.monotonic()
    sender.start()
    try:
        waited = client.get("/api/messages/wait", params={"mailbox": "claude", "subject": "code", "timeout": 10}).json()
    finally:
        sender.join()
    assert waited["timed_out"] is False
    assert waited["message"]["text"].strip() == "482913"
    assert 0.1 < time.monotonic() - started < 5


def test_html_body_and_attachments_are_served_inert(client, settings):
    message = EmailMessage()
    message["From"] = "news@shop.example"
    message["To"] = "claude@fleet.test"
    message["Subject"] = "Newsletter"
    message.set_content("plain version")
    message.add_alternative("<p>html <script>alert(1)</script></p>", subtype="html")
    message.add_attachment(b"<script>alert(1)</script>", maintype="text", subtype="html", filename="../evil page.html")
    client.app.state.service.deliver(message.as_bytes(), "news@shop.example", ["claude@fleet.test"])
    message_id = client.get("/api/messages").json()["messages"][0]["id"]

    full = client.get(f"/api/messages/{message_id}").json()
    assert full["has_html"] is True
    assert full["attachments"] == [
        {"index": 0, "filename": "../evil page.html", "content_type": "text/html", "size": 25}
    ]

    html = client.get(f"/api/messages/{message_id}/html")
    assert html.headers["content-security-policy"].startswith("sandbox;")
    assert "script-src" not in html.headers["content-security-policy"]
    assert html.headers["x-content-type-options"] == "nosniff"

    attachment = client.get(f"/api/messages/{message_id}/attachments/0")
    assert attachment.content == b"<script>alert(1)</script>"
    assert attachment.headers["content-type"] == "application/octet-stream"
    assert attachment.headers["content-disposition"].startswith('attachment; filename="evil_page.html"')
    assert client.get(f"/api/messages/{message_id}/attachments/1").status_code == 404

    plain = _send(client)["delivered"][0]["id"]
    assert client.get(f"/api/messages/{plain}/html").status_code == 404


def test_web_inbox_is_served_with_a_strict_policy(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "<title>Local email</title>" in page.text
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script-src 'self'" in policy
    assert "unsafe-inline" not in policy
    # The page keeps that promise: no inline script, style or handler.
    assert "<script>" not in page.text and "<style" not in page.text and " onclick=" not in page.text
    for asset in ("app.js", "app.css", "favicon.svg"):
        assert f"/static/{asset}" in page.text
        assert client.get(f"/static/{asset}").status_code == 200


def test_unknown_host_is_refused(settings):
    with TestClient(create_app(settings), base_url="http://evil.example") as evil:
        assert evil.get("/api/messages").status_code == 400
        assert evil.get("/").status_code == 400
        refused = evil.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert refused.status_code in (400, 421)


def test_an_open_internet_door_runs_beside_the_local_listener(settings):
    open_door = dataclasses.replace(
        settings, inbound_host="127.0.0.1", inbound_port=0, inbound_domains=("agents.example",)
    )
    with TestClient(create_app(open_door), base_url=BASE) as client:
        health = client.get("/healthz").json()
        door = health["inbound"]
        assert door["domains"] == ["agents.example"] and door["port"] not in (0, health["smtp_port"])
        assert health["relay"] is False

        # The door: mail for the domain is stored, mail for any other is refused.
        with smtplib.SMTP("127.0.0.1", door["port"], timeout=5) as smtp:
            refused = smtp.sendmail(
                "someone@sender.example",
                ["claude@agents.example", "victim@gmail.com"],
                b"Subject: from the internet\r\n\r\nhello\r\n",
            )
        assert list(refused) == ["victim@gmail.com"] and refused["victim@gmail.com"][0] == 550

        # The local listener beside it is still a sink for every address.
        with smtplib.SMTP("127.0.0.1", health["smtp_port"], timeout=5) as smtp:
            assert smtp.sendmail("app@shop.example", ["victim@gmail.com"], b"Subject: local\r\n\r\nhi\r\n") == {}

        boxes = {box["address"]: box["total"] for box in client.get("/api/mailboxes").json()["mailboxes"]}
        assert boxes == {"claude@agents.example": 1, "victim@gmail.com": 1}
        local_only = client.get("/api/messages", params={"mailbox": "victim@gmail.com"}).json()["messages"]
        assert [m["subject"] for m in local_only] == ["local"]


def test_openapi_describes_the_api(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert {"/api/messages", "/api/messages/wait", "/api/messages/{message_id}", "/api/mailboxes", "/healthz"} <= set(
        paths
    )
