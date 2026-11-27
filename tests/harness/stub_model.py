"""A scripted stand-in for the model server. MOCK-NOT-EVIDENCE for R03.

It lets tests drive the validator and the policy boundary with outputs a real model might
produce but cannot be forced to. It speaks the same OpenAI-compatible endpoints as llama-server.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def plan(ids=("unit_tests",), action="RUN_CHECKS", flags=None, rationale="scripted"):
    return json.dumps({"action": action, "selected_check_ids": list(ids), "risk_flags": flags or [],
                       "rationale": rationale})


class StubModel:
    def __init__(self, responses=None, delay=0.0):
        """responses: list of strings, returned in order (the last repeats), or a callable(request, n)->str."""
        self.responses = responses if responses is not None else [plan()]
        self.delay = delay
        self.requests = []
        self._lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def do_GET(self):
                if self.path.startswith("/health"):
                    return self._send(200, {"status": "ok"})
                if self.path.startswith("/v1/models"):
                    return self._send(200, {"data": [{"id": "stub-model"}]})
                self._send(404, {"error": "not found"})

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                try:
                    req = json.loads(body)
                except ValueError:
                    req = {"_raw": body.decode(errors="replace")}
                with stub._lock:
                    n = len(stub.requests)
                    stub.requests.append(req)
                if stub.delay:
                    time.sleep(stub.delay)
                if callable(stub.responses):
                    content = stub.responses(req, n)
                else:
                    content = stub.responses[min(n, len(stub.responses) - 1)]
                self._send(200, {"choices": [{"message": {"role": "assistant", "content": content}}], "usage": {}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def endpoint(self):
        return "http://127.0.0.1:%d" % self.server.server_address[1]

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
