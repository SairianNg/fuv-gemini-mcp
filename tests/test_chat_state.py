import json
import sys
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fuv_gemini import chat_state, config, project_chat, serve


class ChatTest(unittest.TestCase):
    def test_link_validation_race_and_resume(self):
        url = "https://vertexaisearch.cloud.google/home/cid/test/r/project/123/session/456?csesidx=7"
        command = {"role": "user", "content": "FUV-LINK " + url}
        body = {"model": "neon", "messages": [command]}
        with tempfile.TemporaryDirectory() as temp, patch.object(config, "DATA_DIR", temp), patch.object(
                config, "URL", "https://example.test/v1alpha/projects/test/engines/test/assistants/test:streamAssist"):
            Path(temp, "opencode-projects.json").write_text(json.dumps({temp: {"project":"123", "tenant":"test"}}))
            paths = [chat_state.checkpoint(temp, chat) for chat in ("one", "two")]
            fresh = temp + "/fresh"
            first = chat_state.checkpoint(fresh, "first")
            direct = url.replace("/123/", "/777/").replace("/456?", "/888?")
            def link(folder, path, value):
                return serve.answer(dict(body, messages=[{"role":"user", "content":"FUV LINK " + value}]), path, folder)[0]
            self.assertIn("Tenant", link(fresh, first, direct.replace("/test/", "/unknown/")))
            self.assertEqual(link(fresh, first, direct), project_chat.ACK)
            self.assertIn("không thuộc", link(fresh, first, url))
            unused = temp + "/unused"
            second = chat_state.checkpoint(unused, "second")
            self.assertIn("khác", link(unused, second, direct))
            # Rejecting an already claimed session must leave the new folder unregistered.
            self.assertEqual(link(unused, second, url.replace("/456?", "/222?")), project_chat.ACK)
            other = temp + "/other"
            other_chat = chat_state.checkpoint(other, "three")
            reg = dict(body, messages=[{"role":"user", "content":"FUV-PROJECT " + url.split("/session/")[0].replace("/123", "/789") + "/knowledge"}])
            self.assertIn("Đã đăng ký Gemini Project 789", serve.answer(reg, other_chat, other)[0])
            self.assertIn("không thuộc", serve.answer(body, other_chat, other)[0])
            other_url = url.replace("/123/", "/789/").replace("/456?", "/999?")
            self.assertEqual(serve.answer(dict(body, messages=[{"role":"user", "content":"FUV-LINK " + other_url}]), other_chat, other)[0], project_chat.ACK)
            bad = dict(body, messages=[dict(command, content=command["content"].replace("/123/", "/111/"))])
            self.assertIn("không thuộc", serve.answer(bad, paths[0], temp)[0])
            with ThreadPoolExecutor(max_workers=2) as pool:
                replies = list(pool.map(lambda p: serve.answer(body, p, temp)[0], paths))
            self.assertCountEqual([r.splitlines()[0] for r in replies], [project_chat.ACK, "FUV: Session này đã thuộc một chat OpenCode khác."])
            error = next(r for r in replies if r != project_chat.ACK)
            for item in (temp, "Cách xử lý", "project-links.sqlite3", "New chat", "FUV-LINK"):
                self.assertIn(item, error)
            winner = paths[replies.index(project_chat.ACK)]
            self.assertEqual(serve.answer(body, winner, temp)[0], project_chat.ACK)
            seen = []
            def turn(prompt, model, session, project_sources):
                self.assertTrue(project_sources)
                self.assertTrue(session.endswith("/sessions/456"))
                seen.append(prompt)
                return "remembered", "SUCCEEDED", False, session
            body["messages"] += [{"role":"assistant", "content":project_chat.ACK}, {"role":"user", "content":"first question"}]
            with patch.object(serve.transport, "assist_turn", turn):
                serve.answer(body, winner, temp)
                body["messages"] += [{"role":"assistant", "content":"remembered"}, {"role":"user", "content":"second question"}]
                serve.answer(body, winner, temp)
                winner.unlink()  # An expired checkpoint must not erase or switch the binding.
                serve.answer(body, winner, temp)
            self.assertNotIn(url, "".join(seen))
            self.assertNotIn("first question", seen[1])
            self.assertIn("first question", seen[2])

    def test_checkpoint_and_file_reads(self):
        calls = []
        def turn(prompt, model, session):
            calls.append((prompt, session))
            reply = {"tools": [{"tool": "read", "args": {"path": "a.txt"}}]}
            return json.dumps(reply), "SUCCEEDED", False, session or "session-" + str(len(calls))

        with tempfile.TemporaryDirectory() as temp, patch.object(config, "DATA_DIR", temp), patch.object(serve.transport, "assist_turn", turn):
            path = chat_state.checkpoint("A", "chat1")
            messages = [{"role": "user", "content": "Read the sample"}]
            body = {"model": "neon", "tools": [{"type": "function", "function": {"name": "read"}}], "messages": messages}
            serve.answer(body, path)
            for i, value in enumerate(["first sample", "first sample", "updated sample"]):
                call = {"id": str(i), "function": {"name": "read", "arguments": '{"path":"a.txt"}'}}
                messages.extend([{"role": "assistant", "tool_calls": [call]},
                                 {"role": "tool", "tool_call_id": str(i), "content": value}])
                serve.answer(body, path)
            self.assertEqual([s for _, s in calls], ["", "session-1", "session-1", "session-1"])
            self.assertIn("first sample", calls[1][0])
            self.assertNotIn("first sample", calls[2][0])
            self.assertIn("unchanged", calls[2][0])
            self.assertIn("updated sample", calls[3][0])
            self.assertNotIn("Read the sample", calls[3][0])
            self.assertNotIn("updated sample", path.read_text())
            # Identical histories in another folder or another chat must start separately.
            for other in (chat_state.checkpoint("B", "chat1"), chat_state.checkpoint("A", "chat2")):
                serve.answer(body, other)
                self.assertEqual(calls[-1][1], "")
                self.assertEqual(calls[-1][0].count("first sample"), 1)
            # An edit, retry, fork or compaction cannot silently use discarded history.
            messages[0]["content"] = "Edited request"
            serve.answer(body, path)
            self.assertEqual(calls[-1][1], "")
            self.assertIn("Edited request", calls[-1][0])


if __name__ == "__main__":
    unittest.main()
