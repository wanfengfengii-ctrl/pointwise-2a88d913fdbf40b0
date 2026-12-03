import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3

from desks.bootstrap import _validate_config, initialize_venue
from desks.http_api import VenueHTTPHandler
from floor.hall_store import HallStore


def _ready(handler, status=200):
    data = b"{\"ready\":true}" if status == 200 else b"{\"ready\":false}"
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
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
        if self.path != "/ready":
            self.send_error(404)
            return
        try:
            with self.server.store.read_connection() as db:
                db.execute("SELECT id FROM doors LIMIT 1").fetchone()
        except sqlite3.Error:
            _ready(self, 503)
        else:
            _ready(self)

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
    state.mkdir(parents=True, exist_ok=True)
    store = HallStore(hall, state / f"hall-{hall}.sqlite3")
    store.initialize()
    with HTTPServer(address, _HallHandler) as server:
        server.store = store
        yield server


def main():
    parser = argparse.ArgumentParser(description="Guide desk and hall listeners")
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1",))
    parser.add_argument("--port", default=8000, type=int)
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
