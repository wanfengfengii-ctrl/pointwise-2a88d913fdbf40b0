import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from desks.bootstrap import _validate_config, initialize_venue
from desks.http_api import _ERRORS, VenueHTTPHandler, read_json_body
from desks.relay_hall import HallStampService
from floor.hall_store import HallStore
from floor.stamps import StampStore


def _ready(handler, status=200):
    data = b"{\"ready\":true}" if status == 200 else b"{\"ready\":false}"
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def _write_json(handler, status, payload):
    data = json.dumps(payload, ensure_ascii=True).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


class _DeskHandler(VenueHTTPHandler):
    def do_GET(self):
        if self.path == "/ready":
            _ready(self)
        else:
            super().do_GET()


class _HallHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path != "/ready":
            self.send_error(404)
            return
        try:
            with self.server.store.read_connection() as db:
                db.execute("SELECT id FROM doors LIMIT 1").fetchone()
        except sqlite3.Error:
            _ready(self, 503)
        else:
            _ready(self)

    def do_POST(self):
        try:
            url = urlsplit(self.path)
            if url.path != "/stamps" or url.query:
                raise ValueError("endpoint_not_found")
            payload = read_json_body(
                self, {'request_id', 'card_id', 'revision', 'position', 'ticket'})
            result = self.server.stamp_service.submit(payload)
            _write_json(self, 200, result)
        except sqlite3.Error:
            _write_json(self, 503, {'error': 'storage_unavailable'})
        except ValueError as error:
            code = str(error)
            if code not in _ERRORS:
                self.log_error('Hall request failed: %s', error)
                code = 'internal_error'
            _write_json(self, _ERRORS.get(code, 500), {'error': code})

    def log_message(self, message, *args):
        pass


@contextmanager
def open_service(state, config, address, hall=None):
    if hall is None:
        runtime = initialize_venue(state, config)
        try:
            with runtime.http_server(address, quiet=True) as server:
                server.RequestHandlerClass = _DeskHandler
                yield server
        finally:
            runtime.close()
        return

    halls, _ = _validate_config(config)
    if hall not in halls:
        raise ValueError("unknown_hall")
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    store = HallStore(hall, state / f"hall-{hall}.sqlite3")
    store.initialize()
    stamp_service = HallStampService(
        hall, state, halls, StampStore(store))
    with HTTPServer(address, _HallHandler) as server:
        server.store = store
        server.stamp_service = stamp_service
        yield server


def main():
    parser = argparse.ArgumentParser(description="Guide desk and hall listeners")
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1",))
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--hall")
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        with open_service(args.state, config, (args.host, args.port), args.hall) as server:
            print(f"PORT {server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Guide service failed: {error}\n")


if __name__ == "__main__":
    main()
