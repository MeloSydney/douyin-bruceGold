"""Focused deterministic tests for independent chat rendering."""
import base64
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import render_browser_chat as chat


def reviewed(payload):
    return {"blocks": {block["block_id"]: {"score": 0, "evidence": "已人工核对文本，无方向判断"}
                       for block in chat.build_blocks(payload)}}


class ChatRenderTests(unittest.TestCase):
    def payload(self):
        return {
            "group": chat.GROUP, "sender": chat.SENDER, "complete": True,
            "days": ["2026-12-02", "2026-12-03", "2026-12-04"],
            "messages": [
                {"id": "late\"<", "sender": chat.SENDER, "day": "2026-12-04", "order": 2,
                 "time_label": "时间<未知", "text": "<script>alert(1)</script>", "images": []},
                {"id": "later-same-day", "sender": chat.SENDER, "day": "2026-12-04", "order": 3,
                 "time_label": "现在", "text": "最新", "images": []},
                {"id": "unlabeled", "sender": chat.SENDER, "day": "2026-12-04", "order": 4,
                 "time_label": "", "text": "连续消息", "images": []},
                {"id": "early", "sender": chat.SENDER, "day": "2026-12-02", "order": 0,
                 "time_label": "前天", "text": "图", "images": [{"mime": "image/png", "base64": base64.b64encode(
                     b"RIFF\x04\x00\x00\x00WEBP").decode()}]},
            ],
        }

    def test_newest_day_and_message_first(self):
        payload = self.payload()
        document, assets = chat.prepare(payload, reviewed(payload))
        self.assertLess(document.index("2026-12-04</h2>"), document.index("2026-12-02</h2>"))
        self.assertLess(document.index('data-message-id="unlabeled"'), document.index('data-message-id="later-same-day"'))
        self.assertLess(document.index('data-message-id="late&quot;&lt;"'), document.index('data-message-id="early"'))
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", document)
        self.assertNotIn("<script>", document)
        self.assertIn('data-message-id="late&quot;&lt;"', document)
        self.assertIn("时间&lt;未知", document)
        for block in chat.build_blocks(payload):
            self.assertIn(f'<div class="block-id">块 ID：<code>{block["block_id"]}</code></div>', document)
        self.assertEqual(document.count('class="block-id"'), len(chat.build_blocks(payload)))
        self.assertIn("接续此前消息 · 现在（非精确时间）", document)
        self.assertEqual([Path(name).suffix for name in assets], [".webp"])
        self.assertIn("_tempfile/chat_images/", document)

    def test_same_minute_grouping_boundaries_and_order(self):
        payload = self.payload()
        payload["messages"] = [
            {"id": ident, "sender": chat.SENDER, "day": day, "order": order,
             "time_label": label, "text": ident, "images": []}
            for ident, day, order, label in [
                ("first-unlabeled", "2026-12-02", 0, ""),
                ("first-time", "2026-12-02", 1, "13:14"),
                ("inherited", "2026-12-02", 2, ""),
                ("explicit", "2026-12-02", 3, "昨天 13:14"),
                ("date-only", "2026-12-02", 4, "昨天"),
                ("after-date", "2026-12-02", 5, ""),
                ("new-minute", "2026-12-02", 6, "13:15"),
                ("next-day", "2026-12-03", 0, "13:15"),
            ]]
        blocks = chat.build_blocks(payload)
        self.assertEqual([block["message_ids"] for block in blocks], [
            ["next-day"], ["new-minute"], ["after-date"], ["date-only"],
            ["explicit", "inherited", "first-time"], ["first-unlabeled"]])
        self.assertIsNone(blocks[2]["time"])
        self.assertIsNone(blocks[3]["time"])
        self.assertEqual(blocks[4]["time"], "13:14")
        self.assertEqual(blocks[4]["texts"], ["explicit", "inherited", "first-time"])
        document, _ = chat.prepare(payload, reviewed(payload))
        grouped = document.split('data-message-id="explicit"', 1)[0].rsplit('<article', 1)[-1]
        self.assertIn('<div class="block-time">13:14</div>', grouped)
        self.assertEqual(grouped.count('class="block-time"'), 1)
        self.assertLess(grouped.index('class="review"'), grouped.index('class="block-time"'))
        self.assertLess(grouped.index('class="block-time"'), grouped.index('class="block-id"'))
        self.assertNotIn('<header>', document)
        self.assertEqual(blocks, chat.build_blocks(payload))

    def test_relative_header_grouping_chain_boundaries_and_stale_scores(self):
        payload = self.payload()
        payload["messages"] = [
            {"id": ident, "sender": chat.SENDER, "day": day, "order": order,
             "time_label": label, "grouped_with_older": linked, "text": ident, "images": []}
            for ident, day, order, label, linked in [
                ("previous-day", "2026-12-03", 0, "昨天", False),
                ("older-header", "2026-12-04", 1, "23分钟前", False),
                ("middle-hidden", "2026-12-04", 2, "", True),
                ("newer-hidden", "2026-12-04", 3, "", True),
                ("third-party-boundary", "2026-12-04", 4, "", False),
                ("later", "2026-12-04", 5, "现在", False),
            ]]
        blocks = chat.build_blocks(payload)
        self.assertEqual([block["message_ids"] for block in blocks], [
            ["later"], ["third-party-boundary"],
            ["newer-hidden", "middle-hidden", "older-header"], ["previous-day"]])
        self.assertIsNone(blocks[2]["time"])
        document, _ = chat.prepare(payload, reviewed(payload))
        article = document.split('data-message-id="newer-hidden"', 1)[0].rsplit('<article', 1)[-1]
        self.assertIn('<div class="block-time">23分钟前</div>', article)
        self.assertEqual(article.count('class="block-time"'), 1)
        self.assertNotIn('09:28', article)
        old_scores = reviewed(payload)
        payload["messages"][2]["grouped_with_older"] = False
        self.assertNotEqual([block["message_ids"] for block in chat.build_blocks(payload)],
                            [block["message_ids"] for block in blocks])
        with self.assertRaisesRegex(ValueError, "coverage"):
            chat.prepare(payload, old_scores)

    def test_group_link_does_not_cross_day_or_absent_link(self):
        payload = self.payload()
        payload["messages"] = [
            {"id": ident, "sender": chat.SENDER, "day": day, "order": order,
             "time_label": label, "grouped_with_older": linked, "text": ident, "images": []}
            for ident, day, order, label, linked in [
                ("older", "2026-12-03", 0, "23分钟前", False),
                ("new-day", "2026-12-04", 1, "", True),
                ("unlinked", "2026-12-04", 2, "", False),
            ]]
        self.assertEqual([block["message_ids"] for block in chat.build_blocks(payload)],
                         [["unlinked"], ["new-day"], ["older"]])
        payload["messages"][1]["grouped_with_older"] = "true"
        with self.assertRaisesRegex(ValueError, "grouped_with_older"):
            chat.build_blocks(payload)

    def test_metric_summary_counts_blocks_by_day_and_links_evidence(self):
        payload = self.payload()
        payload["messages"] = [
            {"id": "a", "sender": chat.SENDER, "day": "2026-12-03", "order": 0,
             "time_label": "昨天 13:14", "text": "TRIN_量 宽广度 PCR 成交额", "images": []},
            {"id": "b", "sender": chat.SENDER, "day": "2026-12-03", "order": 1,
             "time_label": "", "text": "TRIN_量 再看 PCR", "images": []},
            {"id": "c", "sender": chat.SENDER, "day": "2026-12-04", "order": 2,
             "time_label": "14:00", "text": "PCR 与成交额", "images": []},
            {"id": "d", "sender": chat.SENDER, "day": "2026-12-04", "order": 3,
             "time_label": "14:05", "text": "", "images": [{"mime": "image/webp", "base64": base64.b64encode(
                 b"RIFF\x04\x00\x00\x00WEBP").decode()}]},
        ]
        document, _ = chat.prepare(payload, reviewed(payload))
        summary = document.split('</table>', 1)[0]
        self.assertIn('<tr><th>TRIN_量</th><td>1</td><td>0</td><td>1</td><td>0</td>', summary)
        self.assertIn('<tr><th>PCR</th><td>2</td><td>1</td><td>1</td><td>0</td>', summary)
        self.assertIn('<tr><th>宽广度</th><td>1</td><td>0</td><td>1</td><td>0</td>', summary)
        self.assertIn('提及次数不等于指标实际参与决策的次数', summary)
        self.assertIn('href="#' + chat.build_blocks(payload)[-1]["block_id"] + '"', summary)
        self.assertLess(document.index('量化指标使用概览'), document.index('2026-12-04</h2>'))

    def test_score_tint_escaped_evidence_and_stale_coverage(self):
        payload = self.payload()
        scores = reviewed(payload)
        blocks = chat.build_blocks(payload)
        scores["blocks"][blocks[0]["block_id"]] = {"score": 2, "evidence": "<rise> & bullish"}
        scores["blocks"][blocks[1]["block_id"]] = {"score": -1, "evidence": "回落"}
        document, _ = chat.prepare(payload, scores)
        self.assertIn('class="message_block positive"', document)
        self.assertIn('class="message_block negative"', document)
        self.assertIn('class="message_block neutral"', document)
        self.assertIn("评分 +2 · &lt;rise&gt; &amp; bullish", document)
        self.assertNotIn("<rise>", document)
        scores["blocks"].pop(blocks[0]["block_id"])
        with self.assertRaisesRegex(ValueError, "coverage"):
            chat.prepare(payload, scores)
        scores["blocks"]["old-block"] = {"score": 0, "evidence": "stale"}
        with self.assertRaisesRegex(ValueError, "coverage"):
            chat.prepare(payload, scores)
        original = reviewed(payload)
        payload["messages"][0]["text"] = "changed after review"
        with self.assertRaisesRegex(ValueError, "coverage"):
            chat.prepare(payload, original)
        payload["messages"][0]["text"] = "<script>alert(1)</script>"
        scores = reviewed(payload)
        scores["blocks"][blocks[0]["block_id"]] = {"score": True, "evidence": "x"}
        with self.assertRaisesRegex(ValueError, "integer score"):
            chat.prepare(payload, scores)

    def test_rejects_incomplete_wrong_sender_and_invalid_image(self):
        payload = self.payload()
        payload["complete"] = False
        with self.assertRaises(ValueError):
            chat.prepare(payload, reviewed(self.payload()))
        payload["complete"] = True
        payload["messages"][0]["sender"] = "其他人"
        with self.assertRaises(ValueError):
            chat.prepare(payload, reviewed(self.payload()))
        payload["messages"][0]["sender"] = chat.SENDER
        payload["messages"][3]["images"][0]["base64"] = base64.b64encode(b"not an image").decode()
        with self.assertRaises(ValueError):
            chat.prepare(payload, reviewed(self.payload()))

    def test_output_symlink_preflight_before_input_read(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(chat, "ROOT", Path(directory)), patch.object(chat, "OUTPUT", Path(directory) / "output"):
                with self.assertRaisesRegex(ValueError, "symlinks"):
                    chat.publish(Path(directory) / "missing.json")


if __name__ == "__main__":
    unittest.main()
