"""A slow upstream sends a valid tool call too late. Only Hydrogen's reply reaches OpenCode."""
import json
import sys
import time
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fuv_gemini import serve, transport


class DeadlineTest(unittest.TestCase):
    def test_slow_stream(self):
        calls = []
        release = threading.Event()
        session = "projects/test/sessions/42"
        class FakeGoogle(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                model = body["generationSpec"]["modelId"]
                calls.append((model, body["session"]))
                self.send_response(200)
                self.end_headers()
                neon = model.endswith("neon")
                text = '{"tools":[{"tool":"read","args":{}}]}' if neon else '{"final":"OK"}'
                reply = {"answer":{"replies":[{"groundedContent":{"content":{"text":text}}}]}}
                try:
                    self.wfile.write(b"[")
                    if neon:
                        release.wait(4)
                    self.wfile.write(json.dumps(reply).encode() + b"]")
                except OSError:
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGoogle)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(transport, "URL", "http://127.0.0.1:%d/" % server.server_port), patch.object(
                    transport, "PROJECT", "test"), patch.object(transport._auth, "token", return_value="test"), patch.object(
                    serve, "NEON_WAIT_SECONDS", 0.4):
                started = time.monotonic()
                answer, handle, model = serve._answer_prompt("question", [], {"read":{}}, {"read":{}}, 0, "neon", session, session)
            self.assertLess(time.monotonic() - started, 2.5)
            self.assertEqual((answer[:2], handle, model), (("OK", []), session, "hydrogen"))
            self.assertEqual(calls, [(transport.ALIASES[m], session) for m in ("neon","hydrogen")])
        finally:
            release.set()
            server.shutdown()
            server.server_close()

    def test_auth_error_does_not_switch_model(self):
        with patch.object(serve, "_model_reply", side_effect=RuntimeError("HTTP 401")) as upstream:
            with self.assertRaisesRegex(RuntimeError, "401"):
                serve._answer_prompt("hi", [], {}, {}, 0, "neon", "")
            self.assertEqual(upstream.call_count, 1)


if __name__ == "__main__":
    unittest.main()
