import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fuv_gemini import brave_bridge as bridge, chat_state, config, project_chat, serve


class BridgeTest(unittest.TestCase):
    def test_jobs_via_http(self):
        server = serve.Server(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(route, data, origin=bridge.ORIGIN):
            conn = http.client.HTTPConnection(*server.server_address, timeout=20)
            try:
                conn.request("POST", route, json.dumps(data), {"Origin":origin, "X-FUV-Bridge":"1"})
                response = conn.getresponse()
                return response.status, json.loads(response.read())
            finally:
                conn.close()

        with tempfile.TemporaryDirectory() as folder, patch.object(config, "DATA_DIR", folder), patch.object(
                config, "URL", "https://example.test/v1alpha/projects/example/engines/example/assistants/a"), patch.object(
                bridge, "last_poll", time.monotonic()), ThreadPoolExecutor(max_workers=2) as pool:
            Path(folder, "opencode-projects.json").write_text(json.dumps({folder:{"brave":True, "tenant":"test", "project":"123"}}))
            body = {"model":"neon", "messages":[{"role":"user", "content":"private local question"}]}
            paths = [chat_state.checkpoint(folder, str(i)) for i in range(4)]
            self.assertEqual(post("/brave/poll", {}, "https://example.test")[0], 403)
            with patch.object(serve.transport, "assist_turn", side_effect=lambda q,m,s,**kw: ("OK","SUCCEEDED",False,s)):
                for i, p in enumerate(paths[:2]):
                    answer = pool.submit(serve.answer, body, p, folder)
                    code, job = post("/brave/poll", {})
                    self.assertEqual(code, 200)
                    self.assertEqual(set(job), {"id","project"})
                    self.assertTrue(post("/brave/progress", {"id":job["id"], "result":"compose"})[1]["accepted"])
                    self.assertEqual(post("/brave/finish", {"id":job["id"], "result":job["project"] + "/session/" + str(100+i)})[1], {"accepted":True})
                    self.assertEqual(answer.result(timeout=2)[0], "OK")
                    self.assertTrue(project_chat.lookup(p).endswith("/sessions/" + str(100+i)))
                self.assertEqual(serve.answer(body, paths[0], folder)[0], "OK")
                for path, duplicate in zip(paths[2:], (True, False)):
                    answer = pool.submit(serve.answer, body, path, folder)
                    _, job = post("/brave/poll", {})
                    base = job["project"] if duplicate else job["project"].replace("/123","/124")
                    post("/brave/finish", {"id":job["id"], "result":base + "/session/100"})
                    with self.assertRaises(RuntimeError):
                        answer.result(timeout=2)
                    self.assertIsNone(project_chat.lookup(path))


if __name__ == "__main__":
    unittest.main()
