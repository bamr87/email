"""The SMTP listener, driven by a real SMTP client over a real socket."""

from __future__ import annotations

import asyncio
import dataclasses
import smtplib
from email.message import EmailMessage

import pytest

from fleetmail.service import MailService
from fleetmail.smtp import bound_port, start_smtp, stop_smtp
from fleetmail.store import Store


def _run(service: MailService, client):
    """Start the listener, run `client(port)` in a thread, stop the listener."""

    async def scenario():
        server = await start_smtp(service, "127.0.0.1", 0)
        try:
            return await asyncio.to_thread(client, bound_port(server))
        finally:
            await stop_smtp(server)

    return asyncio.run(scenario())


def test_smtp_delivery_reaches_every_recipient(service: MailService):
    message = EmailMessage()
    message["From"] = "Django App <app@shop.example>"
    message["To"] = "claude@fleet.test"
    message["Cc"] = "ops@fleet.test"
    message["Subject"] = "Confirm your address"
    message.set_content("Your code is 482913.")

    def client(port: int):
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            code, banner = smtp.ehlo("tests")
            assert code == 250
            return smtp.send_message(message, to_addrs=["claude@fleet.test", "ops@fleet.test", "Hidden@Fleet.Test"])

    assert _run(service, client) == {}
    boxes = [box["address"] for box in service.mailboxes()]
    assert boxes == ["claude@fleet.test", "hidden@fleet.test", "ops@fleet.test"]
    stored = service.list(mailbox="claude@fleet.test")["messages"][0]
    assert stored["subject"] == "Confirm your address"
    assert stored["from"] == "Django App <app@shop.example>"
    assert service.get(stored["id"])["text"].strip() == "Your code is 482913."


def test_smtp_accepts_any_domain_and_relays_nothing(service: MailService):
    def client(port: int):
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            return smtp.sendmail("a@fleet.test", ["real.person@gmail.com"], b"Subject: hi\r\n\r\nbody\r\n")

    assert _run(service, client) == {}
    assert [box["address"] for box in service.mailboxes()] == ["real.person@gmail.com"]


def test_smtp_refuses_bad_recipients_and_oversize_mail(settings, tmp_path):
    small = dataclasses.replace(settings, data_dir=tmp_path / "small", max_recipients=1, max_message_bytes=2000)
    store = Store(small.db_path)
    service = MailService(small, store)

    def client(port: int):
        results = {}
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            smtp.ehlo("tests")
            smtp.mail("a@fleet.test")
            results["not an address"] = smtp.rcpt("no-at-sign")[0]
            results["first"] = smtp.rcpt("b@fleet.test")[0]
            results["one too many"] = smtp.rcpt("c@fleet.test")[0]
            smtp.rset()
            with pytest.raises(smtplib.SMTPException):
                smtp.sendmail("a@fleet.test", ["b@fleet.test"], b"Subject: big\r\n\r\n" + b"x" * 5000)
        return results

    try:
        assert _run(service, client) == {"not an address": 553, "first": 250, "one too many": 452}
        assert service.mailboxes() == []
    finally:
        store.close()


def test_smtp_reports_a_storage_failure_instead_of_dropping_the_connection(service: MailService, monkeypatch):
    def broken(**_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(service.store, "add", broken)

    def client(port: int):
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            with pytest.raises(smtplib.SMTPDataError) as caught:
                smtp.sendmail("a@fleet.test", ["b@fleet.test"], b"Subject: hi\r\n\r\nbody\r\n")
            return caught.value.smtp_code

    assert _run(service, client) == 451


def test_a_message_without_a_message_id_gets_one_so_replies_thread(service: MailService):
    def client(port: int):
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            return smtp.sendmail(
                "app@shop.example", ["claude@fleet.test"], b"From: app@shop.example\r\nSubject: bare\r\n\r\nbody\r\n"
            )

    assert _run(service, client) == {}
    stored = service.get(service.list()["messages"][0]["id"])
    assert stored["message_id"].endswith("@fleet.test>")
    assert stored["date"]
    assert stored["subject"] == "bare" and stored["text"].strip() == "body"

    reply = service.reply(stored["id"], text="thanks")
    assert service.get(reply["delivered"][0]["id"])["in_reply_to"] == stored["message_id"]
