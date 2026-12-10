from __future__ import annotations

import asyncio
import dataclasses

import pytest

from fleetmail.message import MailError
from fleetmail.service import MailService, NotFound
from fleetmail.store import Store


def test_send_delivers_one_copy_per_recipient(service: MailService):
    sent = service.send(
        sender="claude", to=["ops@fleet.test", "Amr <amr@fleet.test>"], bcc=["audit"], subject="Hi", text="Hello"
    )
    assert sent["from"] == "claude@fleet.test"
    assert [d["mailbox"] for d in sent["delivered"]] == ["ops@fleet.test", "amr@fleet.test", "audit@fleet.test"]
    boxes = {box["address"]: box for box in service.mailboxes()}
    assert set(boxes) == {"ops@fleet.test", "amr@fleet.test", "audit@fleet.test"}
    assert all(box["total"] == 1 and box["unread"] == 1 for box in boxes.values())

    # A blind copy is in the envelope only: no copy of the message names it.
    audit_copy = service.get(sent["delivered"][2]["id"])
    assert "audit" not in audit_copy["to"]
    assert not any(name.lower() == "bcc" for name, _value in audit_copy["headers"])


def test_any_domain_is_stored_locally(service: MailService):
    sent = service.send(sender="claude", to=["someone@gmail.com"], subject="never leaves", text="x")
    assert service.get(sent["delivered"][0]["id"])["mailbox"] == "someone@gmail.com"


def test_read_state_is_per_mailbox(service: MailService):
    sent = service.send(sender="a", to=["b", "c"], subject="s", text="t")
    first, second = (d["id"] for d in sent["delivered"])
    assert service.get(first, mark_read=True)["read"] is True
    assert service.get(second)["read"] is False
    service.mark(first, False)
    assert service.get(first)["read"] is False


def test_list_filters_and_search(service: MailService):
    service.send(sender="billing@shop.example", to=["claude"], subject="Invoice 42", text="Amount due: 10 EUR")
    service.send(sender="ci@fleet.test", to=["claude"], subject="Build failed", text="job lint exited 1")
    service.send(sender="ci@fleet.test", to=["ops"], subject="Build passed", text="all green")

    assert service.list()["total"] == 3
    assert [m["subject"] for m in service.list(mailbox="claude")["messages"]] == ["Build failed", "Invoice 42"]
    assert service.list(sender="shop.example")["total"] == 1
    assert service.list(subject="build")["total"] == 2
    assert [m["subject"] for m in service.list(query="exited 1")["messages"]] == ["Build failed"]
    # A LIKE wildcard in a search is text, not a pattern.
    assert service.list(query="%")["total"] == 0
    assert service.list(query="_")["total"] == 0

    first = service.list(mailbox="claude")["messages"][-1]["id"]
    assert [m["subject"] for m in service.list(since_id=first)["messages"]] == ["Build passed", "Build failed"]
    page = service.list(limit=1, offset=1)
    assert page["total"] == 3 and len(page["messages"]) == 1


def test_reply_keeps_the_thread(service: MailService):
    sent = service.send(
        sender="Amr <amr@fleet.test>", to=["claude"], cc=["ops"], subject="Status?", text="Where are we?"
    )
    original = service.get(sent["delivered"][0]["id"])
    reply = service.reply(original["id"], text="Done.", reply_all=True)
    assert reply["from"] == "claude@fleet.test"
    assert reply["subject"] == "Re: Status?"
    assert [d["mailbox"] for d in reply["delivered"]] == ["amr@fleet.test", "ops@fleet.test"]
    answer = service.get(reply["delivered"][0]["id"])
    assert answer["in_reply_to"] == original["message_id"]
    assert original["message_id"] in answer["references"]


def test_delete_purge_and_missing(service: MailService):
    sent = service.send(sender="a", to=["b", "c"], subject="s", text="t")
    first = sent["delivered"][0]["id"]
    service.delete(first)
    with pytest.raises(NotFound):
        service.get(first)
    with pytest.raises(NotFound):
        service.delete(first)
    assert service.purge("c") == 1
    assert service.mailboxes() == []


def test_limits_are_enforced(settings, tmp_path):
    small = dataclasses.replace(
        settings, data_dir=tmp_path / "small", max_recipients=2, max_message_bytes=600, max_messages=3
    )
    store = Store(small.db_path)
    service = MailService(small, store)
    try:
        with pytest.raises(MailError, match="too many recipients"):
            service.send(sender="a", to=["b", "c", "d"], subject="s", text="t")
        with pytest.raises(MailError, match="too large"):
            service.send(sender="a", to=["b"], subject="s", text="x" * 2000)
        with pytest.raises(MailError, match="at least one recipient"):
            service.send(sender="a", to=[], subject="s", text="t")
        assert service.mailboxes() == []

        # Retention keeps the newest max_messages and ids never come back.
        ids = [service.send(sender="a", to=["b"], subject=f"n{n}", text="t")["delivered"][0]["id"] for n in range(5)]
        assert [m["subject"] for m in service.list()["messages"]] == ["n4", "n3", "n2"]
        assert ids == sorted(ids) and store.last_id() == ids[-1]
    finally:
        store.close()


def test_wait_returns_an_unread_message_already_there(service: MailService):
    service.send(sender="shop@example.com", to=["claude"], subject="Your code", text="482913")

    async def scenario():
        return await service.wait(mailbox="claude", subject="code", timeout=5, mark_read=True)

    found = asyncio.run(scenario())
    assert found["text"].strip() == "482913"
    assert found["read"] is True

    # It is read now, so the next wait does not hand it out again.
    assert asyncio.run(service.wait(mailbox="claude", timeout=0.05)) is None


def test_wait_wakes_on_delivery_and_respects_filters(service: MailService):
    async def scenario():
        waiting = asyncio.create_task(service.wait(mailbox="claude", sender="ci@", timeout=5))
        await asyncio.sleep(0.05)
        service.send(sender="noise@fleet.test", to=["claude"], subject="ignore me", text="x")
        service.send(sender="ci@fleet.test", to=["ops"], subject="wrong mailbox", text="x")
        await asyncio.sleep(0.05)
        assert not waiting.done()
        service.send(sender="ci@fleet.test", to=["claude"], subject="the one", text="x")
        return await asyncio.wait_for(waiting, 5)

    assert asyncio.run(scenario())["subject"] == "the one"


def test_wait_since_id_ignores_older_mail_and_times_out(service: MailService):
    old = service.send(sender="a", to=["claude"], subject="old", text="x")["delivered"][0]["id"]

    async def scenario():
        nothing = await service.wait(mailbox="claude", since_id=old, timeout=0.05)
        waiting = asyncio.create_task(service.wait(mailbox="claude", since_id=old, timeout=5))
        await asyncio.sleep(0.05)
        service.send(sender="a", to=["claude"], subject="new", text="x")
        return nothing, await asyncio.wait_for(waiting, 5)

    nothing, found = asyncio.run(scenario())
    assert nothing is None
    assert found["subject"] == "new"
    assert not service._waiters


def test_wait_is_woken_from_another_thread(service: MailService):
    async def scenario():
        waiting = asyncio.create_task(service.wait(mailbox="claude", timeout=5))
        await asyncio.sleep(0.05)
        await asyncio.to_thread(service.send, sender="a", to=["claude"], subject="threaded", text="x")
        return await asyncio.wait_for(waiting, 5)

    assert asyncio.run(scenario())["subject"] == "threaded"
