"""Regression tests for the moderation entry point; no HTTP calls leave the test."""
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).resolve().parents[1] / "moderate.py"
AI_URL = "https://ai.invalid/chat"
GITHUB_URL = "https://api.github.com/graphql"
COMMENT_ID = "test-comment"


class ModerationTests(unittest.TestCase):
    def run_moderation(self, content, *, expect_delete=False, envelope=None):
        ai_data = {"choices": [{"message": {"content": content}}]}
        if envelope is not None:
            ai_data = envelope
        ai_response = Mock()
        ai_response.json.return_value = ai_data
        delete_response = Mock()
        delete_response.json.return_value = {
            "data": {"deleteDiscussionComment": {"comment": {"id": COMMENT_ID}}}
        }

        def post(url, **kwargs):
            if url == AI_URL:
                return ai_response
            if url == GITHUB_URL:
                self.assertTrue(expect_delete, "Unexpected GitHub write")
                self.assertEqual(kwargs["json"]["variables"], {"id": COMMENT_ID})
                self.assertIn("deleteDiscussionComment", kwargs["json"]["query"])
                return delete_response
            self.fail(f"Unexpected request: {url}")

        requests = Mock()
        requests.post.side_effect = post
        event = {"comment": {"body": "example", "node_id": COMMENT_ID,
                             "user": {"login": "test-user"}}}
        with tempfile.TemporaryDirectory() as tmp:
            event_path = Path(tmp) / "event.json"
            event_path.write_text(json.dumps(event), encoding="utf-8")
            env = {"GITHUB_EVENT_PATH": str(event_path), "GITHUB_TOKEN": "test",
                   "AI_API_URL": AI_URL, "AI_API_KEY": "test", "AI_MODEL": "test"}
            with patch.dict(os.environ, env, clear=True), \
                 patch.dict(sys.modules, {"requests": requests}), \
                 redirect_stdout(io.StringIO()):
                try:
                    runpy.run_path(str(SCRIPT), run_name="__main__")
                except SystemExit as exc:
                    self.assertEqual(exc.code, 0)
        urls = [call.args[0] for call in requests.post.call_args_list]
        self.assertEqual(urls, [AI_URL, GITHUB_URL] if expect_delete else [AI_URL])

    def decision(self, confidence, action="delete"):
        return json.dumps({"action": action, "confidence": confidence, "reason": "spam"})

    def test_threshold_and_explicit_keep(self):
        for confidence, action, expected in [
            (0, "delete", False), (0.949, "delete", False),
            (0.95, "delete", True), (1, "delete", True),
            (0.99, "keep", False),
        ]:
            with self.subTest(confidence=confidence, action=action):
                self.run_moderation(self.decision(confidence, action),
                                    expect_delete=expected)

    def test_invalid_confidence_never_writes(self):
        for value in [True, False, "1", "0.95", None, [],
                      {"value": 1}, -0.01, 1.01, float("nan"),
                      float("inf"), float("-inf"), 10 ** 300]:
            with self.subTest(value=value):
                self.run_moderation(self.decision(value))
        self.run_moderation('{"action":"delete","confidence":1e999,"reason":"spam"}')

    def test_bad_json_or_schema_never_writes(self):
        for content in [
            "", "not JSON", "[]", "null", "true", "1", '"delete"',
            "{}", '{"action":"delete","reason":"spam"}',
            '{"confidence":1,"reason":"spam"}',
            '{"action":"delete","confidence":1}',
            '{"action":"delete","confidence":1,"reason":null}',
            self.decision(1, "warn"), self.decision(1, ["delete"]),
            '{"action":"keep","action":"delete","confidence":1,"reason":"spam"}',
            '{"action":"delete","confidence":0,"confidence":1,"reason":"spam"}',
            "```json\n" + self.decision(1),
            self.decision(1) + " extra",
        ]:
            with self.subTest(content=content):
                self.run_moderation(content)

    def test_nontext_and_missing_response_content(self):
        for content in [None, 1, {}, []]:
            with self.subTest(content=content):
                self.run_moderation(content)
        self.run_moderation(None, envelope={"choices": []})

    def test_complete_json_fence_is_supported(self):
        self.run_moderation("```json\n" + self.decision(0.95) + "\n```",
                            expect_delete=True)


if __name__ == "__main__":
    unittest.main()
