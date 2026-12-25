"""Every wallet transaction and journal entry read for your characters, kept for good.

ESI only goes back 30 days, so each read adds what's new: an entry already stored
(same character and ID) is left as it is. History stays when a character's login is
removed: it's still ISK you made.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal

from industrytool.market.ledger import JournalEntry, Transaction
from industrytool.store.db import migrate
from industrytool.store.schema import APP_MIGRATIONS


def _stamp(moment: datetime) -> str:
    """UTC, always in the same form, so stored dates sort and compare as text."""
    return moment.astimezone(UTC).isoformat()


class WalletStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._db = conn
        migrate(conn, APP_MIGRATIONS)

    def add_transactions(self, transactions: Iterable[Transaction]) -> int:
        """Store the ones not stored yet; returns how many were new."""
        before = self._db.total_changes
        self._db.executemany(
            """
            INSERT OR IGNORE INTO wallet_transactions (character_id, transaction_id, date,
                type_id, quantity, unit_price, is_buy, location_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (t.character_id, t.transaction_id, _stamp(t.date), t.type_id, t.quantity,
                 str(t.unit_price), int(t.is_buy), t.location_id)
                for t in transactions
            ],
        )  # fmt: skip
        return self._db.total_changes - before

    def add_journal(self, entries: Iterable[JournalEntry]) -> int:
        """Store the ones not stored yet; returns how many were new."""
        before = self._db.total_changes
        self._db.executemany(
            """
            INSERT OR IGNORE INTO wallet_journal
                (character_id, entry_id, date, ref_type, amount, description)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (e.character_id, e.entry_id, _stamp(e.date), e.ref_type, str(e.amount),
                 e.description)
                for e in entries
            ],
        )  # fmt: skip
        return self._db.total_changes - before

    def transactions(self, since: datetime | None = None) -> list[Transaction]:
        rows = self._db.execute(
            """
            SELECT character_id, transaction_id, date, type_id, quantity, unit_price,
                is_buy, location_id
            FROM wallet_transactions WHERE date >= ? ORDER BY date, transaction_id
            """,
            (_stamp(since) if since else "",),
        )
        return [
            Transaction(c, t, datetime.fromisoformat(d), ty, q, Decimal(p), bool(b), loc)
            for c, t, d, ty, q, p, b, loc in rows
        ]

    def journal(self, since: datetime | None = None) -> list[JournalEntry]:
        rows = self._db.execute(
            """
            SELECT character_id, entry_id, date, ref_type, amount, description
            FROM wallet_journal WHERE date >= ? ORDER BY date, entry_id
            """,
            (_stamp(since) if since else "",),
        )
        return [
            JournalEntry(c, e, datetime.fromisoformat(d), r, Decimal(a), desc)
            for c, e, d, r, a, desc in rows
        ]

    def count(self) -> int:
        """Transactions stored, for every character."""
        return int(self._db.execute("SELECT count(*) FROM wallet_transactions").fetchone()[0])

    def earliest(self) -> datetime | None:
        """The oldest stored entry of either kind."""
        row = self._db.execute(
            """
            SELECT min(d) FROM (SELECT min(date) AS d FROM wallet_transactions
                UNION ALL SELECT min(date) FROM wallet_journal)
            """
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None
