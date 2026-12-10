from __future__ import annotations

from email.message import EmailMessage

import pytest

from fleetmail import message as mail


def test_normalize_address_forms():
    assert mail.normalize_address("Claude@Fleet.Test", "fleet.test") == ("", "claude@fleet.test")
    assert mail.normalize_address("Ops Team <ops@example.com>", "fleet.test") == ("Ops Team", "ops@example.com")
    assert mail.normalize_address("claude", "fleet.test") == ("", "claude@fleet.test")


@pytest.mark.parametrize("bad", ["", "   ", "a@b@c", "two words", "a@b\nBcc: x@y", "<>", "a b@c.test"])
def test_normalize_address_rejects(bad):
    with pytest.raises(mail.MailError):
        mail.normalize_address(bad, "fleet.test")


def test_build_then_describe_round_trip():
    built = mail.build(
        sender=("Claude", "claude@fleet.test"),
        to=[("", "ops@fleet.test")],
        cc=[("Amr", "amr@fleet.test")],
        subject="Déploiement terminé ✅",
        text="All green.\nSee the log.",
        html="<p>All <b>green</b>.</p>",
        domain="fleet.test",
        in_reply_to="<abc@fleet.test>",
        references="<abc@fleet.test>",
    )
    raw = built.as_bytes()
    assert b"\r\n" in raw
    parsed = mail.describe(raw)
    assert parsed.subject == "Déploiement terminé ✅"
    assert parsed.from_header == "Claude <claude@fleet.test>"
    assert parsed.to_header == "ops@fleet.test"
    assert parsed.cc_header == "Amr <amr@fleet.test>"
    assert parsed.text.strip() == "All green.\nSee the log."
    assert "<b>green</b>" in parsed.html
    assert parsed.in_reply_to == "<abc@fleet.test>"
    assert parsed.rfc_message_id.endswith("@fleet.test>")
    assert parsed.attachments == ()


def test_build_refuses_header_injection():
    with pytest.raises(mail.MailError):
        mail.build(
            sender=("", "a@fleet.test"), to=[("", "b@fleet.test")], cc=[], subject="hi\r\nBcc: evil@example.com",
            text="x", html=None, domain="fleet.test",
        )  # fmt: skip


def test_html_only_message_gets_readable_text():
    message = EmailMessage()
    message["From"] = "shop@example.com"
    message["To"] = "claude@fleet.test"
    message["Subject"] = "Your code"
    message.set_content(
        "<html><head><style>p{color:red}</style></head><body><p>Your code is <b>482913</b>.</p>"
        "<script>steal()</script><p>Bye&nbsp;now</p></body></html>",
        subtype="html",
    )
    parsed = mail.describe(message.as_bytes())
    assert parsed.text == "Your code is 482913.\n\nBye now"
    assert "steal" not in parsed.text
    assert "color:red" not in parsed.text


def test_attachments_are_described_and_readable():
    message = EmailMessage()
    message["From"] = "a@fleet.test"
    message["To"] = "b@fleet.test"
    message["Subject"] = "report"
    message.set_content("see attached")
    message.add_attachment(b"a,b\n1,2\n", maintype="text", subtype="csv", filename="report.csv")
    message.add_attachment(b"\x89PNG....", maintype="image", subtype="png", filename="chart.png")
    raw = message.as_bytes()
    parsed = mail.describe(raw)
    assert [(a.filename, a.content_type, a.size) for a in parsed.attachments] == [
        ("report.csv", "text/csv", 8),
        ("chart.png", "image/png", 8),
    ]
    described, content = mail.attachment(raw, 1)
    assert described.filename == "chart.png"
    assert content == b"\x89PNG...."
    assert mail.attachment(raw, 2) is None
    assert mail.attachment(raw, -1) is None


def test_malformed_mail_never_raises():
    for raw in (
        b"",
        b"no headers at all",
        b"Subject: =?utf-8?B?!!!broken?=\r\nFrom: <<<>>>\r\nTo: ;;;\r\n\r\nbody",
        b"Content-Type: text/plain; charset=no-such-charset\r\n\r\ncaf\xe9",
        b"Content-Type: multipart/mixed; boundary=x\r\n\r\n--x\r\nContent-Type: text/plain\r\n\r\nhi\r\n",
        bytes(range(256)),
    ):
        parsed = mail.describe(raw)
        assert isinstance(parsed.text, str)
        assert isinstance(parsed.subject, str)


def test_addresses_and_reply_subject():
    assert mail.addresses("Ops <OPS@fleet.test>, b@fleet.test, not-an-address") == ["ops@fleet.test", "b@fleet.test"]
    assert mail.reply_subject("Status") == "Re: Status"
    assert mail.reply_subject("RE: Status") == "RE: Status"
