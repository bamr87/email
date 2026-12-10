"""The message store: one SQLite file, one row per delivered copy.

A message to three recipients is three rows, one in each mailbox, so read
state and deletion are per mailbox with no join. Ids only ever grow
(AUTOINCREMENT), which is what makes `since_id` a safe cursor.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .message import Parsed

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    mailbox        TEXT NOT NULL,
    mail_from      TEXT NOT NULL,
    from_header    TEXT NOT NULL,
    to_header      TEXT NOT NULL,
    cc_header      TEXT NOT NULL,
    subject        TEXT NOT NULL,
    date_header    TEXT NOT NULL,
    rfc_message_id TEXT NOT NULL,
    in_reply_to    TEXT NOT NULL,
    text           TEXT NOT NULL,
    has_html       INTEGER NOT NULL,
    attachments    INTEGER NOT NULL,
    size           INTEGER NOT NULL,
    received_at    TEXT NOT NULL,
    read           INTEGER NOT NULL DEFAULT 0,
    raw            BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_mailbox ON messages (mailbox, id);
"""

_SUMMARY_COLUMNS = (
    "id, mailbox, mail_from, from_header, to_header, cc_header, subject, date_header, "
    "rfc_message_id, in_reply_to, substr(text, 1, 200) AS preview, has_html, attachments, "
    "size, received_at, read"
)

PREVIEW_CHARS = 200


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _summary(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "mailbox": row["mailbox"],
        "from": row["from_header"] or row["mail_from"],
        "to": row["to_header"],
        "cc": row["cc_header"],
        "subject": row["subject"],
        "date": row["date_header"],
        "received_at": row["received_at"],
        "read": bool(row["read"]),
        "message_id": row["rfc_message_id"],
        "in_reply_to": row["in_reply_to"],
        "preview": " ".join(row["preview"].split()),
        "has_html": bool(row["has_html"]),
        "attachments": row["attachments"],
        "size": row["size"],
    }


class Store:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # One connection shared by the event loop and the server's worker
        # threads; the lock makes every statement group atomic across them.
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def add(self, *, mailboxes: list[str], mail_from: str, parsed: Parsed, raw: bytes) -> list[int]:
        """Store one copy per mailbox, all or none. Returns the new ids in order."""
        received_at = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        ids: list[int] = []
        with self._lock:
            self._db.execute("BEGIN")
            try:
                for mailbox in mailboxes:
                    cursor = self._db.execute(
                        "INSERT INTO messages (mailbox, mail_from, from_header, to_header, cc_header, subject, "
                        "date_header, rfc_message_id, in_reply_to, text, has_html, attachments, size, "
                        "received_at, raw) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            mailbox,
                            mail_from,
                            parsed.from_header,
                            parsed.to_header,
                            parsed.cc_header,
                            parsed.subject,
                            parsed.date_header,
                            parsed.rfc_message_id,
                            parsed.in_reply_to,
                            parsed.text,
                            int(bool(parsed.html)),
                            len(parsed.attachments),
                            len(raw),
                            received_at,
                            raw,
                        ),
                    )
                    ids.append(int(cursor.lastrowid or 0))
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
        return ids

    def list(
        self,
        *,
        mailbox: str | None = None,
        unread: bool | None = None,
        sender: str | None = None,
        subject: str | None = None,
        query: str | None = None,
        since_id: int | None = None,
        limit: int = 50,
        offset: int = 0,
        oldest_first: bool = False,
    ) -> list[dict[str, Any]]:
        where, params = self._filters(mailbox, unread, sender, subject, query, since_id)
        order = "ASC" if oldest_first else "DESC"
        sql = f"SELECT {_SUMMARY_COLUMNS} FROM messages{where} ORDER BY id {order} LIMIT ? OFFSET ?"
        with self._lock:
            rows = self._db.execute(sql, (*params, max(1, limit), max(0, offset))).fetchall()
        return [_summary(row) for row in rows]

    def count(
        self,
        *,
        mailbox: str | None = None,
        unread: bool | None = None,
        sender: str | None = None,
        subject: str | None = None,
        query: str | None = None,
        since_id: int | None = None,
    ) -> int:
        where, params = self._filters(mailbox, unread, sender, subject, query, since_id)
        with self._lock:
            return int(self._db.execute(f"SELECT COUNT(*) FROM messages{where}", params).fetchone()[0])

    @staticmethod
    def _filters(
        mailbox: str | None,
        unread: bool | None,
        sender: str | None,
        subject: str | None,
        query: str | None,
        since_id: int | None,
    ) -> tuple[str, tuple[Any, ...]]:
        clauses: list[str] = []
        params: list[Any] = []
        if mailbox:
            clauses.append("mailbox = ?")
            params.append(mailbox.lower())
        if unread is not None:
            clauses.append("read = ?")
            params.append(0 if unread else 1)
        if sender:
            clauses.append("(from_header LIKE ? ESCAPE '\\' OR mail_from LIKE ? ESCAPE '\\')")
            params += [_like(sender)] * 2
        if subject:
            clauses.append("subject LIKE ? ESCAPE '\\'")
            params.append(_like(subject))
        if query:
            clauses.append(
                "(subject LIKE ? ESCAPE '\\' OR from_header LIKE ? ESCAPE '\\' OR mail_from LIKE ? ESCAPE '\\' "
                "OR to_header LIKE ? ESCAPE '\\' OR text LIKE ? ESCAPE '\\')"
            )
            params += [_like(query)] * 5
        if since_id is not None:
            clauses.append("id > ?")
            params.append(since_id)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), tuple(params)

    def get(self, message_id: int) -> dict[str, Any] | None:
        """One message's summary plus its raw bytes, or None."""
        with self._lock:
            row = self._db.execute(
                f"SELECT {_SUMMARY_COLUMNS}, raw FROM messages WHERE id = ?", (message_id,)
            ).fetchone()
        if row is None:
            return None
        summary = _summary(row)
        summary["raw"] = bytes(row["raw"])
        return summary

    def set_read(self, message_id: int, read: bool) -> bool:
        with self._lock:
            cursor = self._db.execute("UPDATE messages SET read = ? WHERE id = ?", (int(read), message_id))
        return cursor.rowcount > 0

    def delete(self, message_id: int) -> bool:
        with self._lock:
            cursor = self._db.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        return cursor.rowcount > 0

    def purge(self, mailbox: str | None = None) -> int:
        """Delete one mailbox's messages, or every message when no mailbox is given."""
        with self._lock:
            if mailbox:
                cursor = self._db.execute("DELETE FROM messages WHERE mailbox = ?", (mailbox.lower(),))
            else:
                cursor = self._db.execute("DELETE FROM messages")
        return cursor.rowcount

    def prune(self, keep: int) -> int:
        """Drop the oldest messages beyond `keep`. Returns how many went."""
        with self._lock:
            cursor = self._db.execute(
                "DELETE FROM messages WHERE id <= COALESCE("
                "(SELECT id FROM messages ORDER BY id DESC LIMIT 1 OFFSET ?), 0)",
                (keep,),
            )
        return cursor.rowcount

    def mailboxes(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT mailbox, COUNT(*) AS total, SUM(read = 0) AS unread, MAX(received_at) AS latest, "
                "MAX(id) AS latest_id FROM messages GROUP BY mailbox ORDER BY mailbox"
            ).fetchall()
        return [
            {
                "address": row["mailbox"],
                "total": row["total"],
                "unread": int(row["unread"] or 0),
                "latest_at": row["latest"],
                "latest_id": row["latest_id"],
            }
            for row in rows
        ]

    def last_id(self) -> int:
        """The highest id ever issued, deleted messages included."""
        with self._lock:
            row = self._db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'messages'").fetchone()
        return int(row[0]) if row else 0
