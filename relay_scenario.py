import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
import sqlite3
from subprocess import PIPE, Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent
STOPS = ["P", "Q", "T"]


class Service:
    def __init__(self, state, hall=None):
        self.state = state
        self.hall = hall
        self.process = None

    def start(self):
        argv = [sys.executable, "-B", "-m", "desks.loopback", "--state", str(self.state),
                "--config", "samples/venue.json", "--port", "0"]
        if self.hall is not None:
            argv.extend(["--hall", self.hall])
        self.process = Popen(argv, cwd=ROOT, stdout=PIPE, text=True)
        with DefaultSelector() as selector:
            selector.register(self.process.stdout, EVENT_READ)
            if not selector.select(timeout=10):
                raise RuntimeError(f"Startup timed out for {self.hall or 'desk'}")
            line = self.process.stdout.readline().strip()
        label, _, port = line.partition(" ")
        if label != "PORT" or not port.isdecimal():
            raise RuntimeError(f"Expected listener port, received {line!r}")
        self.port = int(port)
        assert self.request("GET", "/ready") == {"ready": True}

    def stop(self):
        if self.process is None:
            return
        process, self.process = self.process, None
        try:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        finally:
            process.stdout.close()

    def restart(self):
        self.stop()
        self.start()

    def request(self, method, path, payload=None, expected=200):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            body = None if payload is None else json.dumps(payload).encode("utf-8")
            conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            result = json.loads(response.read())
            assert response.status == expected, (method, path, expected, response.status, result)
            return result
        finally:
            conn.close()


@contextmanager
def lab():
    with TemporaryDirectory() as directory:
        state = Path(directory)
        desk = Service(state)
        east = Service(state, "east")
        west = Service(state, "west")
        try:
            yield desk, east, west
        finally:
            west.stop()
            east.stop()
            desk.stop()


def publish(desk, second_door=False):
    graph = json.loads((ROOT / "samples" / "relay.json").read_text(encoding="utf-8"))
    if second_door:
        graph["edges"][1]["door"] = "W"
    assert desk.request("POST", "/revisions", graph) == {"revision": "relay"}


def issue(desk, stops=STOPS, *, relay=False):
    payload = {"revision": "relay", "checkpoints": stops}
    if relay:
        payload["stamp_halls"] = ["east", "west"]
    return desk.request("POST", "/cards", payload)


def path(card):
    return f"/cards/{card['id']}"


def checkin(desk, card, checkpoint, expected=200):
    return desk.request("POST", path(card) + "/checkin", {"checkpoint": checkpoint}, expected)


def finish(desk, card, expected=200):
    return desk.request("POST", path(card) + "/finish", {}, expected)


def close(desk, door, request_id, expected=200):
    return desk.request("POST", f"/doors/{door}/close", {"request_id": request_id}, expected)


def action_count(desk, hall):
    db = sqlite3.connect(f"{(desk.state / ('hall-' + hall + '.sqlite3')).as_uri()}?mode=ro", uri=True)
    try:
        return db.execute("SELECT COUNT(*) FROM close_actions").fetchone()[0]
    finally:
        db.close()


def baseline():
    with lab() as (desk, east, west):
        desk.start()
        east.start()
        west.start()
        publish(desk)
        card = issue(desk)
        checkin(desk, card, "P")
        assert checkin(desk, card, "T", 409)["error"] == "checkin_out_of_order"
        assert close(desk, "E", "close-east", 409)["error"] == "unsafe_close"
        assert action_count(desk, "east") == 0
        checkin(desk, card, "Q")
        checkin(desk, card, "T")
        receipt = close(desk, "E", "close-east")
        assert action_count(desk, "east") == 1
        assert finish(desk, card)["checkins"] == STOPS
        desk.restart()
        assert desk.request("GET", "/door-orders/close-east") == receipt
        print(json.dumps({"case": "ordered checkin", "first_close": "unsafe_close", "actual_close": receipt}))


def stamp_request(card, previous, position):
    return {"request_id": f"visit-{position}", "card_id": card["id"], "revision": card["revision"],
            "position": position, "ticket": previous["ticket"]}


def receive(desk, card, stamp, expected=200):
    return desk.request("POST", path(card) + "/stamps", {"ticket": stamp["ticket"]}, expected)


def q_only():
    with lab() as (desk, east, _):
        desk.start()
        east.start()
        publish(desk, second_door=True)
        card = issue(desk, relay=True)
        p = checkin(desk, card, "P")
        q = east.request("POST", "/stamps", stamp_request(card, p, 2))
        view = receive(desk, card, q)
        assert view["proven_through"] == 2 and view["stamp_receipts"] == [q["receipt"]]
        close(desk, "E", "walked")
        assert close(desk, "W", "still-ahead", 409)["error"] == "unsafe_close"
        finish(desk, card, 202)
        assert action_count(desk, "west") == 0


def feature():
    with lab() as (desk, east, west):
        desk.start()
        publish(desk, second_door=True)
        card = issue(desk, relay=True)
        other = issue(desk, ["P", "Q"])
        p = checkin(desk, card, "P")
        assert checkin(desk, card, "P") == p
        checkin(desk, card, "Q", 409)
        assert close(desk, "W", "not-yet", 409)["error"] == "unsafe_close"
        desk.stop()

        east.start()
        q_request = stamp_request(card, p, 2)
        east.request("POST", "/stamps", {**q_request, "card_id": other["id"]}, 409)
        east.request("POST", "/stamps", {**q_request, "revision": "different"}, 409)
        q = east.request("POST", "/stamps", q_request)
        east.restart()
        assert east.request("POST", "/stamps", q_request) == q
        east.request("POST", "/stamps", {**q_request, "request_id": "new-number"}, 409)
        east.stop()

        west.start()
        west.request("POST", "/stamps", q_request, 409)
        west.request("POST", "/stamps", stamp_request(card, p, 3), 409)
        t_request = stamp_request(card, q, 3)
        t = west.request("POST", "/stamps", t_request)
        west.restart()
        assert west.request("POST", "/stamps", t_request) == t
        west.request("POST", "/stamps", {**t_request, "ticket": p["ticket"]}, 409)
        west.stop()

        desk.start()
        before = desk.request("GET", path(card))
        assert before["proven_through"] == 1 and before["stamp_receipts"] == []
        receive(desk, card, {"ticket": t["ticket"] + "!"}, 409)
        assert desk.request("GET", path(card)) == before
        assert close(desk, "W", "still-unproven", 409)["error"] == "unsafe_close"
        assert action_count(desk, "west") == 0
        after_t = receive(desk, card, t)
        assert after_t["proven_through"] == 3 and after_t["checkins"] == STOPS
        originals = [q["receipt"], t["receipt"]]
        assert after_t["stamp_receipts"] in ([t["receipt"]], originals)
        west_close = close(desk, "W", "covered-by-t")
        assert close(desk, "E", "other-card", 409)["error"] == "unsafe_close"
        checkin(desk, other, "P")
        checkin(desk, other, "Q")
        finish(desk, other)
        east_close = close(desk, "E", "past-east")
        if after_t["stamp_receipts"] == originals:
            assert finish(desk, card)["stamp_receipts"] == originals
        else:
            finish(desk, card, 202)
            assert not desk.request("GET", path(card))["finished"]

        desk.restart()
        assert desk.request("GET", path(card))["proven_through"] == 3
        assert receive(desk, card, q)["stamp_receipts"] == originals
        result = finish(desk, card)
        assert result["finished"] and result["stamp_receipts"] == originals
        desk.restart()
        assert receive(desk, card, t) == result
        assert finish(desk, card) == result
        assert close(desk, "E", "past-east") == east_close
        assert close(desk, "W", "covered-by-t") == west_close
        assert action_count(desk, "east") == action_count(desk, "west") == 1
        print(json.dumps({"case": "terminal stamp first", "card": result, "closures": [east_close, west_close]}))
    q_only()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the guide desk HTTP scenarios")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--baseline", action="store_true")
    mode.add_argument("--feature", action="store_true")
    args = parser.parse_args()
    if args.baseline:
        baseline()
    else:
        feature()
