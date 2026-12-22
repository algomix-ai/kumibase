"""Local, single-team HTTP server. No authentication or request logging."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

from .api_service import SECURITY_HEADERS, Workspace, error


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # A request target can contain a public-form capability or sensitive search.
        pass

    def end_headers(self):
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        super().end_headers()

    def _request(self):
        workspace = self.server.workspace
        try:
            if self.server.server_address[0].startswith("127."):
                host = self.headers.get("Host", "").partition(":")[0].lower()
                if host not in ("localhost", self.server.server_address[0]):
                    return error(403, "Invalid local host")
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or "Transfer-Encoding" in self.headers:
                raise ValueError
            target = urlsplit(self.path)
            if length > workspace.body_limit:
                return error(413, "Payload too large")
            if self.headers.get("Sec-Fetch-Site") == "cross-site" and self.command != "GET":
                return error(403, "Cross-site write denied")
            return workspace.handle(
                self.command, unquote(target.path), dict(parse_qsl(target.query)),
                self.rfile.read(length), self.headers.get("Content-Type", ""),
            )
        except ValueError:
            return error(400, "Invalid request")

    def do_GET(self):
        result = self._request()
        self.send_response(result.status)
        self.send_header("Content-Type", result.content_type)
        self.send_header("Content-Length", str(len(result.body)))
        for key, value in result.headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(result.body)

    do_POST = do_PATCH = do_GET


def create_server(db_path="kumibase.db", *, host="127.0.0.1", port=8765, demo=False, role=None):
    workspace = Workspace(db_path, demo=demo, role=role)
    with workspace.connect():
        pass  # Initialize or seed before accepting connections.
    server = ThreadingHTTPServer((host, port), _Handler)
    server.workspace = workspace
    return server


def serve(db_path, **options):
    with create_server(db_path, **options) as server:
        host, port = server.server_address
        print(f"KumiBase http://{host}:{port}/  (single team, no authentication)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
