"""Reception-side relay workflow: first-station ticket, out-of-order intake,
proven-progress views and the two-original-receipts finish gate.

The relay card still uses the original ``POST /cards`` response shape and the
original first-station check-in entrance.  Stops 2 and 3 are proven only by
hall original receipts whose opaque tickets are handed to the reception desk.
"""
import json

from floor.stamps import StampStore, find_stamp_ticket
from visits.card_store import CardStore, VisitCard, card_view
from visits.checkin import record_checkin
from visits.finish import finish_card
from visits.relay_store import RelayStore


def validate_stamp_halls(stamp_halls, known_halls) -> tuple[str, str]:
    """Validate the ordered ``stamp_halls`` field: two distinct configured
    hall names, ordered for station 2 then station 3."""
    if not isinstance(stamp_halls, (list, tuple)) or len(stamp_halls) != 2 \
            or isinstance(stamp_halls, (str, bytes)):
        raise ValueError('invalid_stamp_halls')
    if any(not isinstance(hall, str) for hall in stamp_halls):
        raise ValueError('invalid_stamp_halls')
    first, second = stamp_halls
    if first == second or first not in known_halls or second not in known_halls:
        raise ValueError('invalid_stamp_halls')
    return first, second


class RelayService:
    def __init__(self, cards: CardStore, relay: RelayStore, directory):
        self.cards = cards
        self.relay = relay
        self.directory = directory
        self._stamps = {name: StampStore(store)
                        for name, store in directory.halls.items()}

    # -- issuance --------------------------------------------------------

    def configure(self, card: VisitCard, stamp_halls) -> tuple[str, str]:
        halls = validate_stamp_halls(stamp_halls, self.directory.halls.keys())
        self.relay.configure(int(card.id), halls)
        return halls

    # -- first station through the original entrance ----------------------

    def check_in(self, card_id: str, checkpoint: str) -> dict:
        card = self.cards.get(card_id)
        config = self.relay.config_for_card(card_id)
        if config is None:
            progress = record_checkin(self.cards, card_id, checkpoint)
            return {'id': progress.card_id, 'reached': progress.reached,
                    'next_checkpoint': progress.next_checkpoint}

        first_stop = card.checkpoints[0]
        # The original entrance only signs the first station of a relay card;
        # stations 2 and 3 must be signed at their designated halls.
        if checkpoint != first_stop:
            raise ValueError('checkin_out_of_order')

        if card.next_index >= 1:
            # Same original card and first station: re-issue the original
            # first response (including its hand-off ticket), even after a
            # lost answer or a process restart.
            ticket = self.relay.entry_for_card(int(card.id))
            if ticket is None:
                ticket = self.relay.create_entry(int(card.id), card.revision,
                                                  first_stop)
            return {'id': card.id, 'reached': first_stop,
                    'next_checkpoint': card.checkpoints[1], 'ticket': ticket}

        if card.finished:
            raise ValueError('card_finished')
        updated = self.cards.append_checkin(card, checkpoint)
        ticket = self.relay.create_entry(int(card.id), card.revision,
                                         checkpoint)
        return {'id': updated.id, 'reached': updated.checkins[-1],
                'next_checkpoint': updated.next_checkpoint, 'ticket': ticket}

    # -- card view -------------------------------------------------------

    def view(self, card_id: str) -> dict:
        card = self.cards.get(card_id)
        view = card_view(card)
        config = self.relay.config_for_card(card_id)
        if config is None:
            return view

        receipts = []
        for row in self.relay.intake_for_card(int(card.id)):
            found = find_stamp_ticket(self._stamps, row.token)
            if found is not None:
                _, record = found
                receipts.append(record.receipt())
            else:
                # The intake was verified against the hall original; keep
                # the preserved original field values if the hall file is
                # momentarily unreadable.
                receipts.append(json.loads(row.receipt_json))
        receipts.sort(key=lambda receipt: receipt['position'])
        return {**view, 'proven_through': card.next_index,
                'stamp_receipts': receipts}

    # -- reception intake of an out-of-order hall ticket ----------------

    def receive_stamp(self, card_id: str, ticket: str) -> dict:
        if not isinstance(ticket, str) or not ticket:
            raise ValueError('invalid_body')
        card = self.cards.get(card_id)  # unknown_card -> 404
        config = self.relay.config_for_card(card_id)
        if config is None:
            # A normal card has no relay halls; no hall credential can
            # belong to it.
            raise ValueError('stamp_ticket_invalid')

        found = find_stamp_ticket(self._stamps, ticket)
        if found is None:
            # Unknown, forged or damaged credential (including the first
            # station entry ticket, which is not a hall stamp ticket).
            raise ValueError('stamp_ticket_invalid')
        hall_name, record = found
        self._verify_chain(card, config, record)

        existing_position = self.relay.intake_position(int(card.id), record.position)
        if existing_position is not None and existing_position.token != ticket:
            raise ValueError('stamp_conflict')

        receipt_json = json.dumps(record.receipt(), ensure_ascii=False,
                                  separators=(',', ':'))
        self.relay.add_intake(token=ticket, card_key=int(card.id),
                              position=record.position, hall=hall_name,
                              receipt_json=receipt_json)
        # The verified chain proves every station up to ``record.position``;
        # project those arrivals into the card's known progress so door
        # protection shrinks immediately.
        arrivals = tuple((index, card.checkpoints[index])
                         for index in range(record.position))
        self.cards.record_evidence(card.id, arrivals, record.position)
        return self.view(card_id)

    def _verify_chain(self, card: VisitCard, config: tuple[str, str],
                      record) -> None:
        if record.card_id != card.id or record.card_key != int(card.id) \
                or record.revision != card.revision:
            raise ValueError('stamp_binding_conflict')
        if record.position not in (2, 3) or record.hall != config[record.position - 2]:
            raise ValueError('stamp_hall_mismatch')
        if record.checkpoint != card.checkpoints[record.position - 1]:
            raise ValueError('stamp_binding_conflict')

        entry_token = self.relay.entry_for_card(int(card.id))
        if record.position == 2:
            if record.prev_ticket != entry_token:
                raise ValueError('stamp_chain_invalid')
            return

        previous = find_stamp_ticket(self._stamps, record.prev_ticket)
        if previous is None:
            raise ValueError('stamp_chain_invalid')
        previous_hall, previous_record = previous
        if previous_record.position != 2 \
                or previous_record.card_id != card.id \
                or previous_record.revision != card.revision:
            raise ValueError('stamp_chain_invalid')
        if previous_record.hall != config[0] \
                or previous_record.prev_ticket != entry_token:
            raise ValueError('stamp_chain_invalid')

    # -- closure ---------------------------------------------------------

    def finish(self, card_id: str) -> dict:
        card = self.cards.get(card_id)
        config = self.relay.config_for_card(card_id)
        if config is None:
            return card_view(finish_card(self.cards, card_id))

        if card.finished:
            return self.view(card_id)

        rows = self.relay.intake_for_card(int(card.id))
        positions = {row.position for row in rows}
        if not {2, 3}.issubset(positions):
            # Missing either hall's verifiable original receipt: 202, card
            # stays open and all known protection remains in force.
            raise ValueError('stamp_receipts_missing')
        for row in rows:
            found = find_stamp_ticket(self._stamps, row.token)
            if found is None:
                raise ValueError('stamp_receipts_missing')
            _, record = found
            if record.position != row.position or record.card_id != card.id:
                raise ValueError('stamp_receipts_missing')

        self.cards.mark_finished(card)
        return self.view(card_id)
