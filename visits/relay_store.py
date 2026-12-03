"""Desk-database persistence for relay cards.

Three additive tables keep the relay configuration (which hall signs the
second and third stops), the first-station entry ticket issued by the
original check-in entrance, and the hall tickets already accepted by the
reception desk.  Ordinary cards have no row in ``relay_cards`` and keep
using the original flow unchanged.
"""
from dataclasses import dataclass
import json
import secrets
import sqlite3


@dataclass(frozen=True)
class EntryTicket:
    token: str
    card_key: int
    revision: str
    checkpoint: str


@dataclass(frozen=True)
class IntakeRow:
    token: str
    card_key: int
    position: int
    hall: str
    receipt_json: str


class RelayStore:
    def __init__(self, db: sqlite3.Connection, *, create: bool = True):
        self.db = db
        if create:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS relay_cards (
                    card_id INTEGER PRIMARY KEY REFERENCES cards(id),
                    halls TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS relay_entry (
                    card_id INTEGER PRIMARY KEY REFERENCES cards(id),
                    revision TEXT NOT NULL,
                    checkpoint TEXT NOT NULL,
                    token TEXT NOT NULL UNIQUE
                );
                CREATE TABLE IF NOT EXISTS relay_intake (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    token TEXT NOT NULL UNIQUE,
                    card_id INTEGER NOT NULL REFERENCES cards(id),
                    position INTEGER NOT NULL CHECK (position IN (2, 3)),
                    hall TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    UNIQUE (card_id, position)
                );
            ''')

    # -- relay card configuration ---------------------------------------

    def configure(self, card_key: int, halls: tuple[str, str]) -> None:
        with self.db:
            self.db.execute(
                'INSERT INTO relay_cards (card_id, halls) VALUES (?, ?)',
                (card_key, json.dumps(list(halls), separators=(',', ':'))))

    def config_for_card(self, card_id: str) -> tuple[str, str] | None:
        row = self.db.execute(
            'SELECT halls FROM relay_cards WHERE card_id = ?',
            (int(card_id),)).fetchone()
        if row is None:
            return None
        halls = json.loads(row[0])
        return halls[0], halls[1]

    # -- first-station entry ticket -------------------------------------

    def create_entry(self, card_key: int, revision: str,
                      checkpoint: str) -> str:
        token = 'ent_' + secrets.token_urlsafe(24)
        with self.db:
            self.db.execute('''
                INSERT INTO relay_entry (card_id, revision, checkpoint, token)
                VALUES (?, ?, ?, ?)
            ''', (card_key, revision, checkpoint, token))
        return token

    def entry_by_token(self, token: str) -> EntryTicket | None:
        row = self.db.execute('''
            SELECT token, card_id, revision, checkpoint
            FROM relay_entry WHERE token = ?
        ''', (token,)).fetchone()
        if row is None:
            return None
        return EntryTicket(row[0], row[1], row[2], row[3])

    def entry_for_card(self, card_key: int) -> str | None:
        row = self.db.execute(
            'SELECT token FROM relay_entry WHERE card_id = ?',
            (card_key,)).fetchone()
        return None if row is None else row[0]

    # -- reception intake of hall tickets -------------------------------

    def add_intake(self, *, token: str, card_key: int, position: int,
                    hall: str, receipt_json: str) -> None:
        with self.db:
            self.db.execute('''
                INSERT INTO relay_intake
                    (token, card_id, position, hall, receipt_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(token) DO NOTHING
            ''', (token, card_key, position, hall, receipt_json))

    def intake_for_card(self, card_key: int) -> tuple[IntakeRow, ...]:
        rows = self.db.execute('''
            SELECT token, card_id, position, hall, receipt_json
            FROM relay_intake WHERE card_id = ? ORDER BY position, seq
        ''', (card_key,)).fetchall()
        return tuple(IntakeRow(*row) for row in rows)

    def intake_position(self, card_key: int,
                         position: int) -> IntakeRow | None:
        row = self.db.execute('''
            SELECT token, card_id, position, hall, receipt_json
            FROM relay_intake WHERE card_id = ? AND position = ?
        ''', (card_key, position)).fetchone()
        return None if row is None else IntakeRow(*row)
