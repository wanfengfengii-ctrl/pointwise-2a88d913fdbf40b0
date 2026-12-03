from visits.card_store import card_view
from visits.checkin import record_checkin
from visits.finish import finish_card


class VisitorDesk:
    def __init__(self, cards, relay=None):
        self.cards = cards
        self.relay = relay

    def check_in(self, card_id, checkpoint):
        if self.relay is not None:
            return self.relay.check_in(card_id, checkpoint)
        progress = record_checkin(self.cards, card_id, checkpoint)
        return {'id': progress.card_id, 'reached': progress.reached,
                'next_checkpoint': progress.next_checkpoint}

    def finish(self, card_id):
        if self.relay is not None:
            return self.relay.finish(card_id)
        return card_view(finish_card(self.cards, card_id))

    def get_card(self, card_id):
        if self.relay is not None:
            return self.relay.view(card_id)
        return card_view(self.cards.get(card_id))

    def receive_stamp(self, card_id, ticket):
        return self.relay.receive_stamp(card_id, ticket)
