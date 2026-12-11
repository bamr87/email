"""The SMTP listener, driven by a real SMTP client over a real socket."""

from __future__ import annotations

import asyncio
import dataclasses
import shutil
import smtplib
import ssl
from email.message import EmailMessage
from types import SimpleNamespace

import pytest

from fleetmail.service import MailService
from fleetmail.smtp import bound_port, door_tls, received_header, start_smtp, stop_smtp
from fleetmail.store import Store


def _run(service: MailService, client, **listener):
    """Start the listener, run `client(port)` in a thread, stop the listener."""

    async def scenario():
        server = await start_smtp(service, "127.0.0.1", 0, **listener)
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


def test_mail_over_smtp_carries_a_received_line(service: MailService):
    def client(port: int):
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            smtp.ehlo("mail.sender.example")
            return smtp.sendmail("a@sender.example", ["claude@fleet.test"], b"Subject: traced\r\n\r\nbody\r\n")

    assert _run(service, client) == {}
    raw = service.raw(service.list()["messages"][0]["id"])
    first, second = raw.split(b"\r\n")[:2]
    assert first == b"Received: from mail.sender.example ([127.0.0.1])"
    assert second.startswith(b"\tby fleet.test (fleetmail) with ESMTP; ")
    assert service.list()["messages"][0]["subject"] == "traced"


def test_a_received_line_cannot_be_used_to_inject_headers():
    # The HELO name is the client's own claim, so only harmless characters survive.
    session = SimpleNamespace(peer=("203.0.113.9", 4242), host_name="evil\r\nX-Injected: yes (", extended_smtp=False)
    line = received_header(session, "fleet.test").decode()
    assert line.startswith(
        "Received: from evilX-Injected:yes ([203.0.113.9])\r\n\tby fleet.test (fleetmail) with SMTP; "
    )
    assert line.count("\r\n") == 2 and line.endswith("\r\n")
    nameless = SimpleNamespace(peer=None, host_name=None)
    assert received_header(nameless, "fleet.test").startswith(b"Received: from unknown ([unknown])")


def test_the_internet_door_takes_mail_for_its_own_domains_only(service: MailService):
    def client(port: int):
        codes = {}
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            smtp.ehlo("mail.sender.example")
            smtp.mail("someone@sender.example")
            codes["ours"] = smtp.rcpt("claude@agents.example")[0]
            codes["ours, any case"] = smtp.rcpt("Ops@Agents.Example")[0]
            codes["another domain"], refusal = smtp.rcpt("real.person@gmail.com")
            codes["a subdomain"] = smtp.rcpt("x@sub.agents.example")[0]
            codes["a look-alike"] = smtp.rcpt("x@notagents.example")[0]
            codes["data"] = smtp.data(b"Subject: from outside\r\n\r\nhello\r\n")[0]
        return codes, refusal.decode()

    codes, refusal = _run(service, client, accept_domains=("agents.example",))
    assert codes == {
        "ours": 250,
        "ours, any case": 250,
        "another domain": 550,
        "a subdomain": 550,
        "a look-alike": 550,
        "data": 250,
    }
    assert "Relaying denied" in refusal and "agents.example" in refusal
    assert [box["address"] for box in service.mailboxes()] == ["claude@agents.example", "ops@agents.example"]


def test_a_message_only_for_other_domains_is_never_stored(service: MailService):
    def client(port: int):
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            with pytest.raises(smtplib.SMTPRecipientsRefused):
                smtp.sendmail("spam@sender.example", ["victim@gmail.com"], b"Subject: relay me\r\n\r\nx\r\n")

    _run(service, client, accept_domains=("agents.example",))
    assert service.mailboxes() == []


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl program to make a certificate")
def test_the_door_offers_starttls_with_a_certificate_it_makes_once(service: MailService):
    settings = service.settings
    tls = door_tls(settings)
    assert tls is not None
    cert, key = settings.tls_dir / "cert.pem", settings.tls_dir / "key.pem"
    assert cert.is_file() and key.stat().st_mode & 0o777 == 0o600
    made = cert.read_bytes()

    def client(port: int):
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            smtp.ehlo("mail.sender.example")
            assert smtp.has_extn("starttls")
            # As a sending mail server does: encrypt, whoever signed the certificate.
            smtp.starttls(context=ssl._create_unverified_context())
            smtp.ehlo("mail.sender.example")
            return smtp.sendmail("a@sender.example", ["claude@agents.example"], b"Subject: sealed\r\n\r\nbody\r\n")

    assert _run(service, client, accept_domains=("agents.example",), tls=tls) == {}
    raw = service.raw(service.list()["messages"][0]["id"])
    assert b"with ESMTPS; " in raw.split(b"\r\n")[1]

    # A second start reuses the pair, so a sender never sees the certificate change.
    assert door_tls(settings) is not None
    assert cert.read_bytes() == made


def test_the_local_listener_offers_no_starttls(service: MailService):
    def client(port: int):
        with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
            smtp.ehlo("tests")
            return smtp.has_extn("starttls")

    assert _run(service, client) is False
