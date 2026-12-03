"""Original relay sign-in records kept in each hall's own sqlite database.

A hall stamp is the real on-site original receipt (厅签原执).  The outer
``ticket`` returned with the receipt is an opaque capability token that the
next hall (or the reception desk) can resolve back to this record.
"""
from dataclasses import dataclass
import secrets

from floor.hall_store import HallStore


_COLUMNS = ('sequence, request_id, card_key, card_id, revision, position, '
            'checkpoint, prev_ticket, ticket')


@dataclass(frozen=True)
class StampRecord:
    sequence: int
    request_id: str
    card_key: int
    card_id: str
    revision: str
    position: int
    checkpoint: str
    hall: str
    prev_ticket: str
    ticket: str

    def receipt(self) -> dict:
        # Every name/number is a string except ``position``, which stays int.
        return {
            'receipt_id': f'{self.hall}:{self.sequence}',
            'request_id': self.request_id,
            'card_id': self.card_id,
            'revision': self.revision,
            'position': self.position,
            'checkpoint': self.checkpoint,
            'hall': self.hall,
        }


def row_to_record(hall: str, row: tuple) -> StampRecord:
    (sequence, request_id, card_key, card_id, revision, position,
     checkpoint, prev_ticket, ticket) = row
    return StampRecord(sequence, request_id, card_key, card_id, revision,
                       position, checkpoint, hall, prev_ticket, ticket)


class StampStore:
    """Read/write access to ``stamp_records`` in one hall database."""

    def __init__(self, hall_store: HallStore):
        self.hall_store = hall_store
        self.hall = hall_store.hall

    def new_ticket(self) -> str:
        return 'stp_' + secrets.token_urlsafe(24)

    def find_by_request(self, request_id: str) -> StampRecord | None:
        with self.hall_store.read_connection() as db:
            return self.find_by_request_db(db, request_id, self.hall)

    def find_by_ticket(self, ticket: str) -> StampRecord | None:
        with self.hall_store.read_connection() as db:
            return self.find_by_ticket_db(db, ticket, self.hall)

    def find_by_position(self, card_key: int, position: int) -> StampRecord | None:
        with self.hall_store.read_connection() as db:
            return self.find_by_position_db(db, card_key, position, self.hall)

    @staticmethod
    def find_by_request_db(db, request_id: str, hall: str) -> StampRecord | None:
        row = db.execute(
            f'SELECT {_COLUMNS} FROM stamp_records WHERE request_id = ?',
            (request_id,)).fetchone()
        return None if row is None else row_to_record(hall, row)

    @staticmethod
    def find_by_ticket_db(db, ticket: str, hall: str) -> StampRecord | None:
        row = db.execute(
            f'SELECT {_COLUMNS} FROM stamp_records WHERE ticket = ?',
            (ticket,)).fetchone()
        return None if row is None else row_to_record(hall, row)

    @staticmethod
    def find_by_position_db(db, card_key: int, position: int,
                            hall: str) -> StampRecord | None:
        row = db.execute(
            f'SELECT {_COLUMNS} FROM stamp_records '
            'WHERE card_key = ? AND position = ? ORDER BY sequence',
            (card_key, position)).fetchone()
        return None if row is None else row_to_record(hall, row)

    def insert_db(self, db, *, request_id: str, card_key: int, card_id: str,
                  revision: str, position: int, checkpoint: str,
                  prev_ticket: str, ticket: str) -> StampRecord:
        cursor = db.execute('''
            INSERT INTO stamp_records
                (request_id, card_key, card_id, revision, position,
                 checkpoint, prev_ticket, ticket)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (request_id, card_key, card_id, revision, position,
              checkpoint, prev_ticket, ticket))
        return StampRecord(cursor.lastrowid, request_id, card_key, card_id,
                           revision, position, checkpoint, self.hall,
                           prev_ticket, ticket)


def find_stamp_ticket(stores: dict[str, StampStore],
                      ticket: str) -> tuple[str, StampRecord] | None:
    """Resolve an outer ticket across every configured hall database."""
    for hall_name in sorted(stores):
        record = stores[hall_name].find_by_ticket(ticket)
        if record is not None:
            return hall_name, record
    return None
