"""Application service behind a hall listener's ``POST /stamps``.

The receiving hall is fixed by the listener address (``--hall``); the client
never chooses it.  A stamp request is verified only against credentials the
visitor already holds: the previous station's ticket resolves to the desk's
first-station entry record (station 2) or to the preceding hall's original
stamp record (station 3).  All checks are against the shared venue state
directory, so halls keep working while the reception desk process is stopped.
"""
from pathlib import Path
import json
import sqlite3

from floor.hall_store import HallStore
from floor.stamps import StampStore, find_stamp_ticket
from routes.topology import valid_name
from visits.relay_store import RelayStore


class HallStampService:
    def __init__(self, hall: str, state_dir: Path, configured_halls,
                 own_stamps: StampStore):
        self.hall = hall
        self.state_dir = Path(state_dir)
        self.configured_halls = tuple(configured_halls)
        self.own = own_stamps
        self._peer_stamps = {
            name: StampStore(HallStore(
                name, self.state_dir / f'hall-{name}.sqlite3'))
            for name in self.configured_halls if name != hall
        }
        self._all_stamps = {hall: own_stamps, **self._peer_stamps}

    # -- public entry ----------------------------------------------------

    def submit(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError('invalid_body')
        request_id = payload.get('request_id')
        card_id = payload.get('card_id')
        revision = payload.get('revision')
        position = payload.get('position')
        ticket = payload.get('ticket')

        if not all(isinstance(value, str) and value for value in
                   (request_id, card_id, revision, ticket)):
            raise ValueError('invalid_body')
        if not valid_name(request_id) or not valid_name(card_id) \
                or not valid_name(revision):
            raise ValueError('invalid_body')
        if type(position) is not int or position not in (2, 3):
            raise ValueError('invalid_stamp_position')

        # Same processing number re-submitted with identical parameters is a
        # lost-answer / restart replay of the original response.
        existing = self.own.find_by_request(request_id)
        if existing is not None:
            if (existing.card_id == card_id and existing.revision == revision
                    and existing.position == position
                    and existing.prev_ticket == ticket):
                return {'receipt': existing.receipt(), 'ticket': existing.ticket}
            raise ValueError('request_conflict')

        card = self._read_card(card_id)
        config = self._read_config(card['key'])

        self._verify_previous_ticket(position, ticket, card, revision)

        if config is None or config[position - 2] != self.hall:
            raise ValueError('stamp_hall_mismatch')
        if card['revision'] != revision:
            raise ValueError('stamp_binding_conflict')

        checkpoint = card['checkpoints'][position - 1]
        duplicate = self.own.find_by_position(card['key'], position)
        if duplicate is not None:
            # Another processing number cannot perform the same station's
            # real signing a second time.
            raise ValueError('stamp_already_signed')

        new_ticket = self.own.new_ticket()
        with self.own.hall_store.write_transaction() as db:
            replayed = StampStore.find_by_request_db(
                db, request_id, self.hall)
            if replayed is not None:
                if (replayed.card_id == card_id and replayed.revision == revision
                        and replayed.position == position
                        and replayed.prev_ticket == ticket):
                    return {'receipt': replayed.receipt(),
                            'ticket': replayed.ticket}
                raise ValueError('request_conflict')
            repeated = StampStore.find_by_position_db(
                db, card['key'], position, self.hall)
            if repeated is not None:
                raise ValueError('stamp_already_signed')
            record = self.own.insert_db(
                db, request_id=request_id, card_key=card['key'],
                card_id=card_id, revision=revision, position=position,
                checkpoint=checkpoint, prev_ticket=ticket, ticket=new_ticket)
        return {'receipt': record.receipt(), 'ticket': record.ticket}

    # -- verification helpers -------------------------------------------

    def _verify_previous_ticket(self, position, ticket, card, revision):
        """Return the card's first-station entry token when the chain is
        valid; raise a 409 conflict otherwise."""
        if position == 2:
            entry = self._entry_by_token(ticket)
            if entry is None:
                raise ValueError('stamp_ticket_invalid')
            if entry.card_key != card['key'] or entry.revision != revision \
                    or card['revision'] != revision:
                raise ValueError('stamp_binding_conflict')
            return entry.token

        found = find_stamp_ticket(self._all_stamps, ticket)
        if found is None:
            raise ValueError('stamp_ticket_invalid')
        _, previous = found
        if previous.position != 2 or previous.card_id != card['id'] \
                or previous.card_key != card['key'] \
                or previous.revision != revision or card['revision'] != revision:
            raise ValueError('stamp_chain_invalid')
        entry_token = self._entry_for_card(card['key'])
        if previous.prev_ticket != entry_token:
            raise ValueError('stamp_chain_invalid')
        return entry_token

    def _desk_connection(self):
        return sqlite3.connect(self.state_dir / 'desk.sqlite3', timeout=10)

    def _read_card(self, card_id: str) -> dict:
        db = self._desk_connection()
        try:
            row = db.execute('''
                SELECT id, revision FROM cards
                WHERE id = ? AND CAST(id AS TEXT) = ?
            ''', (card_id, card_id)).fetchone()
            if row is None:
                raise ValueError('unknown_card')
            stops = tuple(name for name, in db.execute(
                'SELECT checkpoint FROM card_stops WHERE card_id = ? '
                'ORDER BY position', (row[0],)))
            return {'key': row[0], 'id': str(row[0]),
                    'revision': row[1], 'checkpoints': stops}
        finally:
            db.close()

    def _read_config(self, card_key: int):
        db = self._desk_connection()
        try:
            row = db.execute(
                'SELECT halls FROM relay_cards WHERE card_id = ?',
                (card_key,)).fetchone()
            if row is None:
                return None
            halls = json.loads(row[0])
            return halls[0], halls[1]
        finally:
            db.close()

    def _entry_by_token(self, token: str):
        db = self._desk_connection()
        try:
            store = RelayStore(db, create=False)
            return store.entry_by_token(token)
        finally:
            db.close()

    def _entry_for_card(self, card_key: int) -> str | None:
        db = self._desk_connection()
        try:
            store = RelayStore(db, create=False)
            return store.entry_for_card(card_key)
        finally:
            db.close()
