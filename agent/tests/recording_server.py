import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class RecordingServer:
    def __init__(self, handle_request):
        recorded_requests = self.recorded_requests = []
        recorded_methods = self.recorded_methods = []

        class Handler(BaseHTTPRequestHandler):
            def handle_any_method(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                recorded_requests.append((self.path, dict(self.headers), body))
                recorded_methods.append(self.command)
                status, headers, response_body = handle_request()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(response_body)))
                self.end_headers()
                self.wfile.write(response_body)

            do_POST = do_GET = do_DELETE = do_PUT = handle_any_method

            def log_message(self, *arguments):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
