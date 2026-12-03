"""Relay stamp workflow: two designated halls, chained tickets, out-of-order
reception, the 202 finish gate and protection shrinking with proven progress.

Hall listeners are started in-process on ephemeral ports via the same
``desks.loopback.open_service`` entry point used by the documented command
line, while the reception desk runs on the VenueCase HTTP server.
"""
import contextlib
from http.client import HTTPConnection
import json
import time
from threading import Thread
import unittest

from desks.loopback import open_service
from tests.support import VenueCase, sample


class HallClient:
    def __init__(self, case: VenueCase, hall: str):
        self.case = case
        self.hall = hall
        self._stack = contextlib.ExitStack()
        self.server = self._stack.enter_context(
            open_service(case.root, case.config, ('127.0.0.1', 0), hall=hall))
        self.thread = Thread(target=self.server.serve_forever,
                             kwargs={'poll_interval': 0.01}, daemon=True)
        self.thread.start()
        deadline = time.time() + 10
        while time.time() < deadline:
            status, _ = self.raw('GET', '/ready')
            if status == 200:
                return
            time.sleep(0.05)
        raise RuntimeError(f'hall {hall} did not become ready')

    def raw(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode('utf-8')
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            connection.request(method, path, body=data,
                               headers={'Content-Type': 'application/json'})
            response = connection.getresponse()
            body = json.loads(response.read())
            return response.status, body
        finally:
            connection.close()

    def post(self, path, payload, expected=None):
        status, body = self.raw('POST', path, payload)
        if expected is not None:
            self.case.assertEqual(status, expected, (path, payload, status, body))
        return status, body

    def post_ok(self, path, payload):
        status, body = self.post(path, payload, expected=200)
        return body

    def restart(self):
        self.close()
        new = HallClient(self.case, self.hall)
        self.server = new.server
        self.thread = new.thread
        self._stack = new._stack

    def close(self):
        try:
            self.server.shutdown()
        except Exception:
            pass
        self.server.server_close()
        self.thread.join(timeout=5)
        self._stack.close()


class RelayTests(VenueCase):
    def publish_relay(self, second_door=False):
        graph = sample('relay.json')
        if second_door:
            graph['edges'][1]['door'] = 'W'
        self.assertEqual(self.ok(self.publish(graph)), {'revision': 'relay'})
        return graph

    def issue_relay(self, halls=('east', 'west'), stops=('P', 'Q', 'T')):
        payload = {'revision': 'relay', 'checkpoints': list(stops)}
        if halls is not None:
            payload['stamp_halls'] = list(halls)
        return self.ok(self.request('POST', '/cards', payload))

    @staticmethod
    def stamp_request(card, previous_ticket, position, request_id=None, **overrides):
        payload = {
            'request_id': request_id or f'visit-{position}',
            'card_id': card['id'],
            'revision': card['revision'],
            'position': position,
            'ticket': previous_ticket,
        }
        payload.update(overrides)
        return payload

    def open_halls(self):
        east = HallClient(self, 'east')
        west = HallClient(self, 'west')
        self.addCleanup(west.close)
        self.addCleanup(east.close)
        return east, west

    def test_terminal_ticket_first_unlocks_protection_and_finish(self):
        self.publish_relay(second_door=True)
        east, west = self.open_halls()
        card = self.issue_relay()
        other = self.ok(self.request('POST', '/cards',
                                     {'revision': 'relay', 'checkpoints': ['P', 'Q']}))

        p = self.ok(self.check_in(card['id'], 'P'))
        self.assertTrue(p['ticket'])
        # Same card and first station replays the original response.
        self.assertEqual(self.ok(self.check_in(card['id'], 'P')), p)
        # The ordinary entrance cannot sign stations 2/3 of a relay card.
        self.assertEqual(self.check_in(card['id'], 'Q'),
                         (409, {'error': 'checkin_out_of_order'}))
        # Only P is proven: the Q-T leg via W stays protected.
        self.assertEqual(self.close_door('W', 'not-yet'),
                         (409, {'error': 'unsafe_close'}))

        q_request = self.stamp_request(card, p['ticket'], 2)
        # Cross-card and wrong-revision declarations are conflicts.
        self.assertEqual(east.post('/stamps', {**q_request, 'card_id': other['id']}),
                         (409, {'error': 'stamp_binding_conflict'}))
        self.assertEqual(east.post('/stamps', {**q_request, 'revision': 'different'}),
                         (409, {'error': 'stamp_binding_conflict'}))
        q = east.post_ok('/stamps', q_request)
        self.assertEqual(set(q), {'receipt', 'ticket'})
        self.assertEqual(q['receipt'], {
            'receipt_id': 'east:1', 'request_id': 'visit-2',
            'card_id': card['id'], 'revision': 'relay', 'position': 2,
            'checkpoint': 'Q', 'hall': 'east'})
        self.assertIs(type(q['receipt']['position']), int)
        # Same request re-claims the same original response; a new number
        # cannot re-sign the same station; changing params on the old number
        # is a conflict.
        self.assertEqual(east.post('/stamps', q_request), (200, q))
        self.assertEqual(east.post('/stamps', {**q_request, 'request_id': 'new-number'}),
                         (409, {'error': 'stamp_already_signed'}))
        self.assertEqual(east.post('/stamps', {**q_request, 'ticket': 'ent_changed'}),
                         (409, {'error': 'request_conflict'}))
        east.restart()
        self.assertEqual(east.post('/stamps', q_request), (200, q))

        # The west hall refuses the east-designated station and rejects a
        # position-3 request carrying the first-station ticket.
        self.assertEqual(west.post('/stamps', q_request),
                         (409, {'error': 'stamp_hall_mismatch'}))
        self.assertEqual(
            west.post('/stamps', self.stamp_request(card, p['ticket'], 3)),
            (409, {'error': 'stamp_ticket_invalid'}))

        t_request = self.stamp_request(card, q['ticket'], 3)
        t = west.post_ok('/stamps', t_request)
        self.assertEqual(t['receipt']['hall'], 'west')
        self.assertEqual(t['receipt']['position'], 3)
        self.assertEqual(west.post('/stamps', t_request), (200, t))
        west.restart()
        self.assertEqual(west.post('/stamps', t_request), (200, t))
        self.assertEqual(west.post('/stamps', {**t_request, 'ticket': p['ticket']}),
                         (409, {'error': 'request_conflict'}))

        before = self.ok(self.read_card(card['id']))
        self.assertEqual(before['proven_through'], 1)
        self.assertEqual(before['stamp_receipts'], [])
        # Damaged credential is rejected without changing the view.
        tampered = self.request('POST', f"/cards/{card['id']}/stamps",
                                 {'ticket': t['ticket'] + '!'})
        self.assertEqual(tampered, (409, {'error': 'stamp_ticket_invalid'}))
        self.assertEqual(self.ok(self.read_card(card['id'])), before)
        self.assertEqual(self.close_door('W', 'still-unproven'),
                         (409, {'error': 'unsafe_close'}))

        # Terminal ticket first: the full chain proves P-Q-T immediately.
        after_t = self.ok(self.request('POST', f"/cards/{card['id']}/stamps",
                                       {'ticket': t['ticket']}))
        self.assertEqual(after_t['proven_through'], 3)
        self.assertEqual(after_t['checkins'], ['P', 'Q', 'T'])
        self.assertEqual(after_t['next_checkpoint'], None)
        self.assertEqual(after_t['stamp_receipts'], [t['receipt']])

        # The relay card no longer protects W; the ordinary in-transit card
        # still protects the E leg it has not walked.
        west_close = self.ok(self.close_door('W', 'covered-by-t'))
        self.assertEqual(self.close_door('E', 'other-card'),
                         (409, {'error': 'unsafe_close'}))

        # Q's original receipt has not been received yet: closure waits 202.
        self.assertEqual(self.finish(card['id']),
                         (202, {'error': 'stamp_receipts_missing'}))
        self.assertFalse(self.ok(self.read_card(card['id']))['finished'])

        self.ok(self.check_in(other['id'], 'P'))
        self.ok(self.check_in(other['id'], 'Q'))
        self.ok(self.finish(other['id']))
        east_close = self.ok(self.close_door('E', 'past-east'))

        # Late Q ticket supplements the missing original receipt.
        after_q = self.ok(self.request('POST', f"/cards/{card['id']}/stamps",
                                       {'ticket': q['ticket']}))
        originals = [q['receipt'], t['receipt']]
        self.assertEqual(after_q['stamp_receipts'], originals)
        result = self.ok(self.finish(card['id']))
        self.assertTrue(result['finished'])
        self.assertEqual(result['stamp_receipts'], originals)
        self.assertEqual(result['proven_through'], 3)

        # Reopen the reception runtime: progress and intake survive.
        self.reopen()
        self.assertEqual(self.ok(self.read_card(card['id']))['proven_through'], 3)
        self.assertEqual(self.request('POST', f"/cards/{card['id']}/stamps",
                                      {'ticket': t['ticket']}), (200, result))
        self.assertEqual(self.ok(self.finish(card['id'])), result)
        self.assertEqual(self.close_door('E', 'past-east'), (200, east_close))
        self.assertEqual(self.close_door('W', 'covered-by-t'), (200, west_close))
        self.assertEqual(self.action_count('east'), 1)
        self.assertEqual(self.action_count('west'), 1)

    def test_q_only_still_protects_later_w_leg(self):
        self.publish_relay(second_door=True)
        east, west = self.open_halls()
        card = self.issue_relay()
        p = self.ok(self.check_in(card['id'], 'P'))
        q = east.post_ok('/stamps', self.stamp_request(card, p['ticket'], 2))
        view = self.ok(self.request('POST', f"/cards/{card['id']}/stamps",
                                    {'ticket': q['ticket']}))
        self.assertEqual(view['proven_through'], 2)
        self.assertEqual(view['checkins'], ['P', 'Q'])
        self.assertEqual(view['next_checkpoint'], 'T')
        self.assertEqual(view['stamp_receipts'], [q['receipt']])
        # The walked P-Q leg (E) is free; the unproven Q-T leg (W) is covered.
        self.assertTrue(self.ok(self.close_door('E', 'walked'))['action_id'])
        self.assertEqual(self.close_door('W', 'still-ahead'),
                         (409, {'error': 'unsafe_close'}))
        self.assertEqual(self.action_count('west'), 0)
        self.assertEqual(self.finish(card['id']),
                         (202, {'error': 'stamp_receipts_missing'}))
        # The unused west hall never wrote a close action.
        self.assertEqual(west.raw('GET', '/ready')[0], 200)

    def test_field_shape_and_unknown_errors(self):
        self.publish_relay()
        bad_halls = [
            ['east'], ['east', 'west', 'east'], ['east', 'east'],
            ['east', 'nowhere'], 'east', [1, 2], None,
        ]
        for halls in bad_halls:
            with self.subTest(halls=halls):
                status, payload = self.request('POST', '/cards', {
                    'revision': 'relay', 'checkpoints': ['P', 'Q', 'T'],
                    'stamp_halls': halls})
                self.assertEqual(status, 400)
                self.assertEqual(payload, {'error': 'invalid_stamp_halls'})

        self.assertEqual(self.request('POST', '/cards', {
            'revision': 'relay', 'checkpoints': ['P', 'Q'],
            'stamp_halls': ['east', 'west']}),
            (400, {'error': 'invalid_checkpoints'}))

        ordinary = self.issue_relay(halls=None, stops=('P', 'Q', 'T'))
        got = self.ok(self.read_card(ordinary['id']))
        self.assertEqual(set(got),
                         {'id', 'revision', 'checkpoints', 'checkins',
                          'next_checkpoint', 'finished'})

        east = HallClient(self, 'east')
        self.addCleanup(east.close)
        base = {'request_id': 'r1', 'card_id': '1', 'revision': 'relay',
                'position': 2, 'ticket': 'x'}
        missing_ticket = {key: value for key, value in base.items() if key != 'ticket'}
        self.assertEqual(east.post('/stamps', missing_ticket),
                         (400, {'error': 'invalid_body'}))
        for position in ('2', 4, True, None):
            with self.subTest(position=position):
                self.assertEqual(east.post('/stamps', {**base, 'position': position}),
                                 (400, {'error': 'invalid_stamp_position'}))
        self.assertEqual(east.post('/stamps', {**base, 'ticket': 123}),
                         (400, {'error': 'invalid_body'}))
        self.assertEqual(east.post('/stamps', {**base, 'card_id': '999',
                                               'ticket': 'ent_missing'}),
                         (404, {'error': 'unknown_card'}))

        self.assertEqual(self.request('POST', '/cards/999/stamps', {'ticket': 'x'}),
                         (404, {'error': 'unknown_card'}))
        self.assertEqual(self.request('POST', f"/cards/{ordinary['id']}/stamps",
                                      {'ticket': 'stp_missing'}),
                         (409, {'error': 'stamp_ticket_invalid'}))
        self.assertEqual(self.request('POST', f"/cards/{ordinary['id']}/stamps",
                                      {'ticket': 5}),
                         (400, {'error': 'invalid_body'}))
        self.assertEqual(self.request('POST', f"/cards/{ordinary['id']}/stamps", {}),
                         (400, {'error': 'invalid_body'}))

    def test_terminal_ticket_releases_east_on_plain_relay_graph(self):
        # The exact sample layout from RELAY.md: P-Q crosses E, Q-T has no
        # door.  The reception gets T's ticket before Q's; the card has
        # walked every segment and E must be released immediately.
        self.publish_relay(second_door=False)
        east, west = self.open_halls()
        card = self.issue_relay()
        p = self.ok(self.check_in(card['id'], 'P'))
        self.assertEqual(self.close_door('E', 'protected-at-p'),
                         (409, {'error': 'unsafe_close'}))

        q = east.post_ok('/stamps', self.stamp_request(card, p['ticket'], 2))
        t = west.post_ok('/stamps', self.stamp_request(card, q['ticket'], 3))

        after_t = self.ok(self.request('POST', f"/cards/{card['id']}/stamps",
                                       {'ticket': t['ticket']}))
        self.assertEqual(after_t['proven_through'], 3)
        east_close = self.ok(self.close_door('E', 'released-by-t'))
        self.assertEqual(east_close['hall'], 'east')
        self.assertEqual(east_close['door_id'], 'E')

        # Q's original receipt is still uncollected -> closure waits.
        self.assertEqual(self.finish(card['id']),
                         (202, {'error': 'stamp_receipts_missing'}))
        self.ok(self.request('POST', f"/cards/{card['id']}/stamps",
                             {'ticket': q['ticket']}))
        finished = self.ok(self.finish(card['id']))
        self.assertTrue(finished['finished'])
        self.assertEqual([r['position'] for r in finished['stamp_receipts']], [2, 3])

    def test_reversed_hall_order_is_honored(self):
        # stamp_halls order is station order, not venue config order:
        # station 2 is signed at west and station 3 at east.
        self.publish_relay(second_door=False)
        east, west = self.open_halls()
        card = self.issue_relay(halls=('west', 'east'))
        config_row = self.case_runtime_relay_config(card['id'])
        self.assertEqual(config_row, ('west', 'east'))

        p = self.ok(self.check_in(card['id'], 'P'))
        q = west.post_ok('/stamps', self.stamp_request(card, p['ticket'], 2))
        self.assertEqual(q['receipt']['hall'], 'west')
        # East must refuse the station-2 request; west must refuse station 3
        # with Q's ticket (that ticket belongs to west's own record chain).
        self.assertEqual(east.post('/stamps', self.stamp_request(card, p['ticket'], 2)),
                         (409, {'error': 'stamp_hall_mismatch'}))
        t = east.post_ok('/stamps', self.stamp_request(card, q['ticket'], 3))
        self.assertEqual(t['receipt']['hall'], 'east')

        view = self.ok(self.request('POST', f"/cards/{card['id']}/stamps",
                                    {'ticket': t['ticket']}))
        self.assertEqual(view['proven_through'], 3)
        self.assertEqual([r['hall'] for r in view['stamp_receipts']], ['east'])
        self.ok(self.request('POST', f"/cards/{card['id']}/stamps",
                             {'ticket': q['ticket']}))
        finished = self.ok(self.finish(card['id']))
        self.assertEqual([r['hall'] for r in finished['stamp_receipts']],
                         ['west', 'east'])
        self.assertEqual([r['position'] for r in finished['stamp_receipts']], [2, 3])

    def case_runtime_relay_config(self, card_id):
        return self.runtime.relay.relay.config_for_card(card_id)

    def test_ticket_belongs_to_another_relay_card(self):
        self.publish_relay()
        east, _ = self.open_halls()
        first = self.issue_relay()
        second = self.issue_relay()
        p1 = self.ok(self.check_in(first['id'], 'P'))
        p2 = self.ok(self.check_in(second['id'], 'P'))
        q1 = east.post_ok('/stamps', self.stamp_request(first, p1['ticket'], 2))
        # Q1's ticket submitted against the second card is a cross-item conflict.
        self.assertEqual(
            self.request('POST', f"/cards/{second['id']}/stamps",
                         {'ticket': q1['ticket']}),
            (409, {'error': 'stamp_binding_conflict'}))
        # The second card's own entry ticket is not a hall stamp ticket.
        self.assertEqual(
            self.request('POST', f"/cards/{second['id']}/stamps",
                         {'ticket': p2['ticket']}),
            (409, {'error': 'stamp_ticket_invalid'}))


if __name__ == '__main__':
    unittest.main(verbosity=2)
