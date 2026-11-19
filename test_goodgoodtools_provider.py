import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("goodgoodtools_provider", Path(__file__).with_name("goodgoodtools_provider.py"))
provider = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provider)


class ParserTests(unittest.TestCase):
    def test_existing_result_shape(self):
        result = provider._parse_result(
            "7708763588010587776",
            "https://www.douyin.com/video/7708763588010587776",
            "Example",
            "原文内容",
            "[00:00.18-00:02.18] 第一段\n[01:32.10-01:35.00] 最后一段",
        )
        self.assertEqual(result["segments"][0], {"start_ms": 180, "end_ms": 2180, "text": "第一段"})
        self.assertEqual(result["segments"][-1]["end_ms"], 95000)
        self.assertEqual(result["duration_ms"], None)
        self.assertEqual(result["transcript"], "原文内容")

    def test_rejects_wrong_video_and_invalid_subtitles(self):
        with self.assertRaises(ValueError):
            provider._parse_result("7708763588010587776", "https://www.douyin.com/video/7708952000079301775", "Wrong", "", "[00:00-00:01] Wrong")
        for subtitles in ("[00:02-00:01] backwards", "[00:00-00:02] a\n[00:01-00:03] overlap", "chapters, not subtitles", ""):
            with self.subTest(subtitles=subtitles), self.assertRaises(ValueError):
                provider._segments(subtitles)

    def test_short_link_resolution_must_match_video(self):
        response = type("Response", (), {"url": "https://www.douyin.com/video/7708763588010587776", "close": lambda self: None})()
        with patch.object(provider.requests, "get", return_value=response):
            self.assertEqual(provider._video_id("https://v.douyin.com/abc/"), "7708763588010587776")
        with self.assertRaises(ValueError):
            provider._video_id("https://example.com/video/7708763588010587776")

    def test_wrapper_passes_opt_in_and_validates_browser_result(self):
        result = {"video_id": "7708763588010587776", "status": "ok",
                  "task_url": "https://www.douyin.com/video/7708763588010587776",
                  "title": "Sample", "raw": "正文", "subtitle": "[00:00.18-00:02.18] 第一段"}
        completed = type("Completed", (), {"returncode": 0, "stdout": json.dumps(result), "stderr": ""})()
        with patch.object(provider.subprocess, "run", return_value=completed) as run:
            actual = provider.fetch_goodgoodtools(result["task_url"], submit=True, timeout=15)
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"video_id": "7708763588010587776", "submit": True, "timeout": 15})
        self.assertEqual(actual["segments"][0]["start_ms"], 180)

        result["task_url"] = "https://www.douyin.com/video/7708952000079301775"
        completed.stdout = json.dumps(result)
        with patch.object(provider.subprocess, "run", return_value=completed), self.assertRaisesRegex(ValueError, "another video"):
            provider.fetch_goodgoodtools("https://www.douyin.com/video/7708763588010587776")

    def test_single_pending_and_error_raise_clear_exceptions(self):
        pending = type("Completed", (), {"returncode": 0, "stdout": json.dumps(
            {"video_id": "7708763588010587776", "status": "pending", "error": "Queue did not finish"}), "stderr": ""})()
        with patch.object(provider.subprocess, "run", return_value=pending), self.assertRaisesRegex(LookupError, "not completed"):
            provider.fetch_goodgoodtools("https://www.douyin.com/video/7708763588010587776")
        failed = type("Completed", (), {"returncode": 0, "stdout": json.dumps(
            {"video_id": "7708763588010587776", "status": "error", "error": "Task failed"}), "stderr": ""})()
        with patch.object(provider.subprocess, "run", return_value=failed), self.assertRaisesRegex(RuntimeError, "Task failed"):
            provider.fetch_goodgoodtools("https://www.douyin.com/video/7708763588010587776")

    def test_batch_adapter_parses_ok_pending_error_and_rejects_duplicates(self):
        outcomes = [
            {"video_id": "7708763588010587776", "status": "ok", "task_url": "https://www.douyin.com/video/7708763588010587776",
             "title": "Sample", "raw": "正文", "subtitle": "[00:00.18-00:02.18] 第一段"},
            {"video_id": "7708952000079301775", "status": "pending", "error": "Queue did not finish"},
            {"video_id": "7708436354917416847", "status": "error", "error": "Task failed"},
        ]
        completed = type("Completed", (), {"returncode": 0, "stdout": json.dumps(outcomes), "stderr": ""})()
        with patch.object(provider.subprocess, "run", return_value=completed) as run:
            actual = provider.fetch_goodgoodtools_batch(
                ["https://www.douyin.com/video/7708763588010587776",
                 "https://www.douyin.com/video/7708952000079301775",
                 "https://www.douyin.com/video/7708436354917416847"],
                submit=True, timeout=15, max_concurrency=2)
        self.assertEqual(json.loads(run.call_args.kwargs["input"]),
                         {"videos": ["7708763588010587776", "7708952000079301775", "7708436354917416847"],
                          "submit": True, "timeout": 15, "max_concurrency": 2})
        self.assertEqual(actual["7708763588010587776"]["status"], "ok")
        self.assertEqual(actual["7708763588010587776"]["result"]["segments"][0]["start_ms"], 180)
        self.assertEqual(actual["7708952000079301775"], {"status": "pending", "error": "Queue did not finish"})
        self.assertEqual(actual["7708436354917416847"], {"status": "error", "error": "Task failed"})
        with self.assertRaisesRegex(ValueError, "Duplicate video"):
            provider.fetch_goodgoodtools_batch(["https://www.douyin.com/video/7708763588010587776"] * 2)

    def test_default_goodgoodtools_dispatch_submits_without_flag(self):
        completed = type("Completed", (), {"returncode": 0, "stdout": json.dumps(
            {"task_url": "https://www.douyin.com/video/7708763588010587776", "title": "Sample",
             "raw": "正文", "subtitle": "[00:00.18-00:02.18] 第一段"}), "stderr": ""})()
        with patch.object(provider.subprocess, "run", return_value=completed) as run:
            provider.fetch_goodgoodtools("https://www.douyin.com/video/7708763588010587776")
        self.assertTrue(json.loads(run.call_args.kwargs["input"])["submit"])

    def test_batch_rejects_invalid_concurrency(self):
        with self.assertRaisesRegex(ValueError, "max_concurrency"):
            provider.fetch_goodgoodtools_batch(["https://www.douyin.com/video/7708763588010587776"],
                                               max_concurrency=0)


if __name__ == "__main__":
    unittest.main()
