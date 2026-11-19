import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from core import save
from render_subtitles import _atomic_write, render_combined, render_subtitle

VIDEO_A = "7708763588010587776"  # Nov 16, GoodGoodTools
VIDEO_B = "7709056825397005730"  # Nov 17, local ASR


def result(video_id, published):
    return {"video_id": video_id, "title": f'<t>{video_id}</t>', "transcript": "RAW_ONLY",
            "provider": "local" if video_id != VIDEO_A else "goodgoodtools",
            "published_at": published, "published_source": "Douyin detail create_time",
            "segments": [{"start_ms": 0, "end_ms": 1000, "text": f"seg <b>{video_id}</b>"},
                         {"start_ms": 1000, "end_ms": 2300, "text": "second & final"}]}


def write(directory, video_id, published):
    return save(result(video_id, published), f"https://www.douyin.com/video/{video_id}",
                Path(directory))


def annotate(root, *video_ids):
    entries = {video_id: {"summary": f"Summary <{video_id}> & clear.", "score": -1,
                          "scope": "大盘整体", "timescale": "未来两个交易日",
                          "evidence": "[00:00] 下行 <risk> & uncertain"}
               for video_id in video_ids}
    (root / "_tempfile" / "analysis.json").write_text(
        json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    return entries


class TempfileLayoutHtmlTests(unittest.TestCase):
    def test_save_places_pairs_in_tempfile_and_combined_in_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            md = write(root, VIDEO_A, "2026-11-16T21:39:48+08:00")
            annotate(root, VIDEO_A)
            self.assertEqual(md.parent, root / "_tempfile")
            self.assertTrue((root / "_tempfile" / f"{md.stem}.raw.json").exists())
            page = render_combined(root)
            self.assertEqual(page.parent, root)
            self.assertTrue(page.name.endswith("_BruceGold_字幕汇总.html"))

    def test_two_sources_descending_escaped_with_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root, VIDEO_A, "2026-11-16T21:39:48+08:00")
            write(root, VIDEO_B, "2026-11-17T16:37:44+08:00")
            annotate(root, VIDEO_A, VIDEO_B)
            text = render_combined(root).read_text(encoding="utf-8")
            self.assertEqual(text.count('class="sub-card"'), 2)
            self.assertLess(text.index(f"&lt;t&gt;{VIDEO_B}&lt;/t&gt;"), text.index(f"&lt;t&gt;{VIDEO_A}&lt;/t&gt;"))
            self.assertIn(f"seg &lt;b&gt;{VIDEO_A}&lt;/b&gt;", text)
            self.assertNotIn(f"<b>{VIDEO_A}</b>", text)
            self.assertEqual(text.count("RAW_ONLY"), 0)  # transcript blob never duplicated
            self.assertIn("local ASR", text)
            self.assertIn("goodgoodtools (web subtitle extraction)", text)
            self.assertEqual(text.count("总结归纳"), 2)
            self.assertEqual(text.count('class="market-stance"'), 2)
            self.assertEqual(text.count("AI分析未经人工复核"), 3)
            self.assertIn("Summary &lt;" + VIDEO_A + "&gt; &amp; clear.", text)
            self.assertIn("下行 &lt;risk&gt; &amp; uncertain", text)
            self.assertNotIn("Summary <" + VIDEO_A + ">", text)
            self.assertIn("市场态度：-1", text)
            self.assertIn("未来两个交易日", text)

    def test_missing_raw_pair_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            md = write(root, VIDEO_A, "2026-11-16T21:39:48+08:00")
            annotate(root, VIDEO_A)
            (root / "_tempfile" / f"{md.stem}.raw.json").unlink()
            with self.assertRaises((FileNotFoundError, ValueError)):
                render_combined(root)

    def test_standalone_writes_root_html_and_refuses_existing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            md = write(root, VIDEO_A, "2026-11-16T21:39:48+08:00")
            annotate(root, VIDEO_A)
            page = render_subtitle(md)
            self.assertEqual(page, root / f"{md.stem}.html")
            text = page.read_text(encoding="utf-8")
            self.assertIn(f"seg &lt;b&gt;{VIDEO_A}&lt;/b&gt;", text)
            self.assertIn("未经人工核对", text)
            # cached per-video HTML is preserved; fresh render refuses silently replacing it
            page.write_text("cached", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                render_subtitle(md)
            self.assertEqual(page.read_text(encoding="utf-8"), "cached")
            render_subtitle(md, overwrite=True)
            self.assertIn("未经人工核对", page.read_text(encoding="utf-8"))

    def test_missing_analysis_preserves_existing_page_and_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = write(root, VIDEO_A, "2026-11-16T21:39:48+08:00")
            annotate(root, VIDEO_A)
            page = render_combined(root)
            previous = page.read_bytes()
            second = write(root, VIDEO_B, "2026-11-17T16:37:44+08:00")
            with self.assertRaisesRegex(ValueError, VIDEO_B):
                render_combined(root)
            self.assertEqual(page.read_bytes(), previous)
            self.assertTrue(first.exists() and second.exists())
            self.assertTrue(second.with_name(second.stem + ".raw.json").exists())
            annotate(root, VIDEO_A, VIDEO_B)
            updated = render_combined(root).read_bytes()
            self.assertNotEqual(updated, previous)
            self.assertIn(VIDEO_B.encode(), updated)

    def test_invalid_score_and_evidence_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root, VIDEO_A, "2026-11-16T21:39:48+08:00")
            entries = annotate(root, VIDEO_A)
            for field, value in (("score", -3), ("score", True),
                                 ("evidence", "unlocated"),
                                 ("evidence", "[99:59] outside"),
                                 ("scope", "")):
                original = entries[VIDEO_A][field]
                entries[VIDEO_A][field] = value
                (root / "_tempfile" / "analysis.json").write_text(
                    json.dumps(entries, ensure_ascii=False), encoding="utf-8")
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    render_combined(root)
                entries[VIDEO_A][field] = original
            self.assertEqual(list(root.glob("*.html")), [])

    def test_save_retains_pair_when_analysis_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            md = save(result(VIDEO_A, "2026-11-16T21:39:48+08:00"),
                      f"https://www.douyin.com/video/{VIDEO_A}", root)
            self.assertTrue(md.is_file())
            self.assertTrue(md.with_suffix(".raw.json").is_file())
            self.assertEqual(list(root.glob("*.html")), [])
            with self.assertRaises(FileNotFoundError):
                render_combined(root)
            self.assertEqual(list(root.glob("*.html")), [])
            annotate(root, VIDEO_A)
            self.assertIn(VIDEO_A, render_combined(root).read_text(encoding="utf-8"))

    def test_atomic_write_cleans_temp_and_keeps_target_on_failure(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch("render_subtitles.os.replace", side_effect=OSError("interrupted")):
            target = Path(directory) / "page.html"
            target.write_text("original", encoding="utf-8")
            with self.assertRaises(OSError):
                _atomic_write(target, "replacement")
            self.assertEqual(target.read_text(encoding="utf-8"), "original")
            self.assertEqual([p.name for p in Path(directory).iterdir()], ["page.html"])


if __name__ == "__main__":
    unittest.main()
