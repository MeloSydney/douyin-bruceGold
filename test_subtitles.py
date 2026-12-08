import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
from datetime import datetime
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from enrich_browser_export import enrich, main as enrich_main

from batch import batch, cover_headline, enumerate_creator_export, list_works, load_whitelist, select_works, whitelist_match
from cli import subtitle
from core import find_existing_subtitle, provider_label, save, validate


class ContractTests(unittest.TestCase):

    def test_reject_wrong_id_and_overlap(self):
        sample = {"video_id": "7708763588010587776", "duration_ms": 95000,
                  "transcript": "test", "segments": [{"start_ms": 0, "end_ms": 1000, "text": "test"}]}
        with self.assertRaisesRegex(ValueError, "different video"):
            validate(sample, "7708763588010587777")
        sample["segments"].append({"start_ms": 500, "end_ms": 1200, "text": "more"})
        with self.assertRaisesRegex(ValueError, "reversed"):
            validate(sample, sample["video_id"])

    def test_publish_date_required_and_filename(self):
        result = {"video_id": "7708763588010587776", "transcript": "原文", "provider": "local",
                  "segments": [{"start_ms": 0, "end_ms": 1000, "text": "字幕"}]}
        with self.assertRaisesRegex(ValueError, "publish timestamp"):
            validate(result, result["video_id"])
        result["published_at"] = "2026-11-16T21:39:48+08:00"
        result["published_source"] = "Douyin detail create_time"
        with tempfile.TemporaryDirectory() as directory:
            target = save(result, "https://www.douyin.com/video/7708763588010587776", Path(directory))
            self.assertEqual(target.name, "1116_20261116_213948_7708763588010587776_字幕.md")
            self.assertEqual(target.read_text().count("- URL:"), 1)

    def test_pin_duplicate_boundary_and_filter(self):
        tz = ZoneInfo("Asia/Shanghai")
        now = datetime(2026, 11, 17, 9, tzinfo=tz)
        def work(id_, day, desc="market"):
            return {"aweme_id": id_, "create_time": int(datetime(2026, 11, day, 0, tzinfo=tz).timestamp()), "desc": desc}
        with patch("batch.cover_ocr", side_effect=[("market", "https://cover/1", []),
                                                   ("other", "https://cover/2", [])]) as ocr:
            chosen, skipped = select_works([work("7708763588010587776", 12), work("7708763588010587777", 13),
                                            work("7708763588010587777", 13), work("7708763588010587778", 17, "market")],
                                           today=now, cover_pattern="market")
        self.assertEqual(ocr.call_count, 2)
        self.assertEqual([x["video_id"] for x in chosen], ["7708763588010587777"])
        self.assertEqual(len(skipped), 3)
        self.assertEqual(chosen[0]["cover_text"], "market")
        self.assertTrue(chosen[0]["published_at"].endswith("+08:00"))


    def test_listing_only_writes_one_canonical_url(self):
        tz = ZoneInfo("Asia/Shanghai")
        published = datetime.now(tz)
        work = {"aweme_id": "7708763588010587776", "desc": "交易心得 股民日常 反弹 下跌 成交量",
                "create_time": int(published.timestamp())}
        with tempfile.TemporaryDirectory() as directory, \
             patch("batch.enumerate_creator", return_value=[work]), \
             patch("batch.cover_ocr", return_value=("√市场研判 托而不举", "https://cover.example/image",
                                                    [{"x": 0.26, "y": 0.74, "h": 0.13, "text": "√市场研判"},
                                                     {"x": 0.50, "y": 0.41, "h": 0.15, "text": "托而不举"},
                                                     {"x": 0.50, "y": 0.25, "h": 0.16, "text": "中期南下"}])), \
             patch("batch.subtitle", side_effect=AssertionError("listing must not transcribe")):
            report = list_works("MS4wLjABverified", output=Path(directory), upstream=Path(directory), python="python")
            text = Path(report["file"]).read_text()
            self.assertEqual(len(report["selected"]), 1)
            self.assertEqual(text.count("https://www.douyin.com/video/7708763588010587776"), 1)
            self.assertIn("| 市场研判 托而不举 中期南下 | https://www.douyin.com/video/7708763588010587776 |", text)
            self.assertNotIn("封面类型", text)
            self.assertEqual(report["selected"][0]["source_title"], "交易心得 股民日常 反弹 下跌 成交量")
            self.assertEqual(set(report["stage_seconds"]), {"enumeration", "cover_listing"})
            self.assertEqual(json.loads(Path(report["report_file"]).read_text())["stage_seconds"], report["stage_seconds"])

    def test_cover_headline_groups_full_visible_title_and_filters_table_noise(self):
        rows = [{"x": 0.29, "y": 0.94, "h": 0.03, "text": "机构净加多4812手"},
                {"x": 0.50, "y": 0.67, "h": 0.09, "text": "钱真好骗"},
                {"x": 0.49, "y": 0.46, "h": 0.10, "text": "沪深300情绪指标"},
                {"x": 0.51, "y": 0.41, "h": 0.10, "text": "自媒体的"},
                {"x": 0.50, "y": 0.23, "h": 0.11, "text": "忽悠宝典"},
                {"x": 0.12, "y": 0.14, "h": 0.11, "text": "封面出品"}]
        label, source, _ = cover_headline(rows)
        self.assertEqual((label, source), ("钱真好骗 自媒体的 忽悠宝典", "prominent cover headline"))
        labelled = [{"x": 0.62, "y": 0.81, "h": 0.12, "text": "√市场研判"},
                    {"x": 0.50, "y": 0.41, "h": 0.15, "text": "托而不举"},
                    {"x": 0.50, "y": 0.25, "h": 0.16, "text": "中期南下"},
                    {"x": 0.64, "y": 0.82, "h": 0.20, "text": "宝藏"}]
        self.assertEqual(cover_headline(labelled)[0], "宝藏 市场研判 托而不举 中期南下")
        self.assertEqual(cover_headline(labelled[:3])[0], "市场研判 托而不举 中期南下")
        self.assertEqual(cover_headline([{"x": 0.64, "y": 0.82, "h": 0.20, "text": "宝藏"}])[0], "宝藏")
        self.assertEqual(cover_headline([{"x": 0.14, "y": 0.31, "h": 0.03, "text": "比长*"}])[0], None)

    def test_cover_headline_does_not_infer_description_collection(self):
        work = {"aweme_id": "7708952000079301775", "desc": "数据证伪合集：旧描述",
                "create_time": int(datetime(2026, 11, 17, 9, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())}
        rows = [{"x": 0.13, "y": 0.59, "text": "钱真好骗"}]
        with patch("batch.cover_ocr", return_value=("钱真好骗", "https://cover.example/image", rows)):
            selected, _ = select_works([work], today=datetime(2026, 11, 17, tzinfo=ZoneInfo("Asia/Shanghai")))
        self.assertEqual(selected[0]["cover_type"], "钱真好骗")
        self.assertEqual(selected[0]["cover_type_source"], "prominent cover headline")
        self.assertNotIn("collection", selected[0])

    def test_whitelist_match_and_missing_file(self):
        self.assertEqual(whitelist_match("市场研判 托而不举", ["市场研判", "宝藏"]), (True, ["市场研判"]))
        self.assertEqual(whitelist_match("钱真好骗 自媒体的 忽悠宝典", ["市场研判", "宝藏"]), (False, []))
        self.assertEqual(whitelist_match("anything", None), (True, []))
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(load_whitelist(Path(directory) / "whitelist"))

    def test_whitelist_marks_all_selected_rows(self):
        tz = ZoneInfo("Asia/Shanghai")
        def work(id_, day, title):
            return {"aweme_id": id_, "create_time": int(datetime(2026, 11, day, 0, tzinfo=tz).timestamp()),
                    "desc": "source", "item_title": title}
        market_rows = [{"x": 0.5, "y": 0.5, "h": 0.1, "text": "市场研判"}]
        money_rows = [{"x": 0.5, "y": 0.5, "h": 0.1, "text": "钱真好骗"}]
        with patch("batch.cover_ocr", side_effect=[("市场研判", "https://cover/1", market_rows),
                                                   ("钱真好骗", "https://cover/2", money_rows)]):
            selected, _ = select_works([work("7708763588010587776", 16, "a"),
                                        work("7708952000079301775", 17, "b")],
                                       today=datetime(2026, 11, 17, tzinfo=tz),
                                       whitelist=["市场研判"])
        self.assertEqual(len(selected), 2)
        self.assertEqual(selected[0]["whitelist_allowed"], True)
        self.assertEqual(selected[0]["whitelist_matched"], ["市场研判"])
        self.assertEqual(selected[1]["whitelist_allowed"], False)
        self.assertEqual(selected[1]["whitelist_matched"], [])

    class NovemberClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 19, 12, tzinfo=tz)

    def test_listing_shows_blocked_rows_with_marker(self):
        tz = ZoneInfo("Asia/Shanghai")
        work = {"aweme_id": "7708952000079301775", "desc": "source",
                "create_time": int(datetime(2026, 11, 17, 9, tzinfo=tz).timestamp())}
        rows = [{"x": 0.5, "y": 0.5, "h": 0.1, "text": "钱真好骗"}]
        with tempfile.TemporaryDirectory() as directory, \
             patch("batch.datetime", self.NovemberClock), \
             patch("batch.enumerate_creator", return_value=[work]), \
             patch("batch.cover_ocr", return_value=("钱真好骗", "https://cover.example/image", rows)), \
             patch("batch.load_whitelist", return_value=["市场研判"]), \
             patch("batch.subtitle", side_effect=AssertionError("listing must not transcribe")):
            report = list_works("MS4wLjABverified", output=Path(directory), upstream=Path(directory), python="python")
            text = Path(report["file"]).read_text()
        self.assertIn("⛔禁止", text)
        self.assertNotIn("✅允许", text)
        self.assertEqual(report["selected"][0]["whitelist_allowed"], False)

    def test_batch_blocks_disallowed_transcription(self):
        tz = ZoneInfo("Asia/Shanghai")
        work = {"aweme_id": "7708952000079301775", "desc": "source",
                "create_time": int(datetime(2026, 11, 17, 9, tzinfo=tz).timestamp())}
        rows = [{"x": 0.5, "y": 0.5, "h": 0.1, "text": "钱真好骗"}]
        with tempfile.TemporaryDirectory() as directory, \
             patch("batch.datetime", self.NovemberClock), \
             patch("batch.enumerate_creator", return_value=[work]), \
             patch("batch.cover_ocr", return_value=("钱真好骗", "https://cover.example/image", rows)), \
             patch("batch.load_whitelist", return_value=["市场研判"]), \
             patch("batch.subtitle", side_effect=AssertionError("blocked video must not transcribe")) as sub:
            report = batch("MS4wLjABverified", output=Path(directory), provider="local",
                           upstream=Path(directory), python="python")
            self.assertEqual(json.loads((Path(directory) / "_tempfile" / "MS4wLjABverified_batch.json").read_text())["stage_seconds"], report["stage_seconds"])
        self.assertEqual(sub.call_count, 0)
        self.assertEqual(report["results"][0]["status"], "blocked")
        self.assertIn("whitelist", report["results"][0]["reason"])
        self.assertEqual(report["stage_seconds"]["transcription"], 0.0)
        self.assertEqual(report["stage_seconds"]["goodgoodtools_queue"], 0.0)

    def test_transcribe_with_works_json_lists_and_gates(self):
        tz = ZoneInfo("Asia/Shanghai")
        def work(id_, day, title):
            return {"aweme_id": id_, "create_time": int(datetime(2026, 11, day, 9, tzinfo=tz).timestamp()),
                    "desc": "source", "item_title": title}
        works = [work("7708763588010587776", 16, "a"),   # 市场研判 -> allowed
                 work("7708952000079301775", 17, "b"),   # 钱真好骗 -> blocked
                 work("7707565827210758370", 15, "c")]    # 宝藏 -> allowed but fails
        titles = {"7708763588010587776": "市场研判", "7708952000079301775": "钱真好骗",
                  "7707565827210758370": "宝藏"}
        def ocr(item, cache=None):
            t = titles[item["aweme_id"]]
            return (t, "https://cover.example/image", [{"x": 0.5, "y": 0.5, "h": 0.2, "text": t}])
        calls = []
        def fake_subtitle(url, **kwargs):
            vid = url.rsplit("/", 1)[-1]
            calls.append((vid, kwargs.get("published_at"), kwargs.get("submit")))
            if vid == "7707565827210758370":
                raise RuntimeError("ASR failed for this video")
            return {"video_id": vid, "file": f"/tmp/{vid}.md", "attempts": [{"provider": "local", "status": "ok"}]}
        class FrozenClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 11, 19, 12, tzinfo=tz)
        with tempfile.TemporaryDirectory() as directory, \
             patch("batch.datetime", FrozenClock), \
             patch("batch.enumerate_creator_export", return_value=works), \
             patch("batch.cover_ocr", side_effect=ocr), \
             patch("batch.load_whitelist", return_value=["市场研判", "宝藏"]), \
             patch("batch.subtitle", side_effect=fake_subtitle):
            report = batch("MS4wLjABverified", output=Path(directory), provider="auto",
                           upstream=Path(directory), python="python",
                           works_json=Path(directory) / "manifest.json")
            # Blocked video never reaches the subtitle provider.
            self.assertEqual([c[0] for c in calls], ["7708763588010587776", "7707565827210758370"])
            self.assertFalse(any(c[2] for c in calls))  # never submits
            by_id = {r["video_id"]: r for r in report["results"]}
            self.assertEqual(by_id["7708763588010587776"]["status"], "ok")
            self.assertEqual(by_id["7708952000079301775"]["status"], "blocked")
            self.assertEqual(by_id["7707565827210758370"]["status"], "error")
            # Listing markdown lists ALL rows with markers, not just allowed.
            listing = Path(report["file"]).read_text()
            self.assertIn("✅允许", listing)
            self.assertIn("⛔禁止", listing)
            self.assertEqual(listing.count("| https://www.douyin.com/video/"), 3)
            self.assertTrue((Path(directory) / "_tempfile" / "MS4wLjABverified_batch.json").exists())

    def test_transcribe_rejects_incomplete_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "manifest.json"
            manifest.write_text(json.dumps({"sec_uid": "MS4wLjABverified", "items": []}))
            with self.assertRaisesRegex(RuntimeError, "pagination"):
                batch("MS4wLjABverified", output=Path(directory), provider="auto",
                      upstream=Path(directory), python="python", works_json=manifest)

    def _saved_result(self, video_id="7708763588010587776", provider="goodgoodtools"):
        return {"video_id": video_id, "title": "样例", "author": "作者", "duration_ms": 95000,
                "published_at": "2026-11-16T21:39:48+08:00", "published_source": "Douyin detail create_time",
                "transcript": "托而不举 中期南下", "provider": provider,
                "source_url": f"https://www.douyin.com/video/{video_id}",
                "segments": [{"start_ms": 0, "end_ms": 2000, "text": "托而不举"},
                             {"start_ms": 2000, "end_ms": 4000, "text": "中期南下"}]}

    def test_new_source_succeeds_without_analysis_and_preserves_combined_html(self):
        result = self._saved_result()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            combined = output / "1118_BruceGold_字幕汇总.html"
            combined.write_text("previous verified edition", encoding="utf-8")
            target = save(result, result["source_url"], output)
            self.assertTrue(target.is_file())
            self.assertTrue(target.with_suffix(".raw.json").is_file())
            self.assertFalse((output / "_tempfile" / "analysis.json").exists())
            self.assertEqual(combined.read_text(encoding="utf-8"), "previous verified edition")

    def test_find_existing_subtitle_reuses_valid_pair(self):
        result = self._saved_result()
        with tempfile.TemporaryDirectory() as directory:
            target = save(result, result["source_url"], Path(directory))
            info = find_existing_subtitle(result["video_id"], result["published_at"], Path(directory))
            self.assertEqual(info["file"], str(target))
            self.assertEqual(info["provider_label"], "goodgoodtools (web subtitle extraction)")
            # Legacy raw without provider_label still resolves a label.
            raw = target.with_suffix(".raw.json")
            payload = json.loads(raw.read_text())
            payload["result"].pop("provider_label", None)
            raw.write_text(json.dumps(payload))
            info = find_existing_subtitle(result["video_id"], result["published_at"], Path(directory))
            self.assertEqual(info["provider_label"], "goodgoodtools (web subtitle extraction)")

    def test_find_existing_subtitle_fails_closed_on_bad_pair(self):
        result = self._saved_result()
        with tempfile.TemporaryDirectory() as directory:
            target = save(result, result["source_url"], Path(directory))
            raw = target.with_suffix(".raw.json")
            # Malformed raw JSON.
            raw.write_text("{not json")
            with self.assertRaisesRegex(ValueError, "not valid JSON"):
                find_existing_subtitle(result["video_id"], result["published_at"], Path(directory))
            # Raw result publish time disagrees with the verified (filename) time.
            save(result, result["source_url"], Path(directory), overwrite=True)
            payload = json.loads(raw.read_text())
            payload["result"]["published_at"] = "2026-11-15T00:00:00+08:00"
            raw.write_text(json.dumps(payload))
            with self.assertRaisesRegex(ValueError, "publish time"):
                find_existing_subtitle(result["video_id"], result["published_at"], Path(directory))
            # Only one of the pair present.
            raw.unlink()
            with self.assertRaisesRegex(ValueError, "incomplete"):
                find_existing_subtitle(result["video_id"], result["published_at"], Path(directory))
            # Neither present -> None (generate).
            target.unlink()
            self.assertIsNone(find_existing_subtitle(result["video_id"], result["published_at"], Path(directory)))

    def test_batch_reuses_existing_subtitle_without_provider(self):
        tz = ZoneInfo("Asia/Shanghai")
        vid = "7708763588010587776"
        work = {"aweme_id": vid, "create_time": int(datetime(2026, 11, 16, 21, 39, 48, tzinfo=tz).timestamp()),
                "desc": "source", "item_title": "市场研判"}
        rows = [{"x": 0.5, "y": 0.5, "h": 0.2, "text": "市场研判"}]
        result = self._saved_result(vid)
        with tempfile.TemporaryDirectory() as directory, \
             patch("batch.datetime", self.NovemberClock), \
             patch("batch.enumerate_creator_export", return_value=[work]), \
             patch("batch.cover_ocr", return_value=("市场研判", "https://cover.example/image", rows)), \
             patch("batch.load_whitelist", return_value=["市场研判"]), \
             patch("batch.subtitle", side_effect=AssertionError("must reuse, not transcribe")) as sub:
            save(result, result["source_url"], Path(directory))
            combined = Path(directory) / "1118_BruceGold_字幕汇总.html"
            combined.write_text("previous verified edition", encoding="utf-8")
            report = batch("MS4wLjABverified", output=Path(directory), provider="auto",
                           upstream=Path(directory), python="python",
                           works_json=Path(directory) / "manifest.json")
            self.assertFalse((Path(directory) / "_tempfile" / "analysis.json").exists())
            self.assertEqual(combined.read_text(encoding="utf-8"), "previous verified edition")
        self.assertEqual(sub.call_count, 0)
        self.assertEqual(report["results"][0]["status"], "existing")
        self.assertEqual(report["results"][0]["provider_label"], "goodgoodtools (web subtitle extraction)")

    def test_incomplete_pagination_does_not_publish_list(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch("batch.enumerate_creator", side_effect=RuntimeError("missing second page")):
            output = Path(directory) / "listing"
            with self.assertRaisesRegex(RuntimeError, "missing second page"):
                list_works("MS4wLjABverified", output=output, upstream=Path(directory), python="python")
            self.assertFalse(output.exists())

    def test_failed_browser_export_preserves_existing_listing(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            existing = output / "1117_20261117_作品清单.md"
            existing.write_text("verified listing")
            with patch("batch.enumerate_creator_export", side_effect=RuntimeError("incomplete browser export")):
                with self.assertRaisesRegex(RuntimeError, "incomplete browser export"):
                    list_works("MS4wLjABverified", output=output, upstream=None, python="python",
                               works_json=output / "incomplete.json")
            self.assertEqual(existing.read_text(), "verified listing")

    def test_browser_export_requires_complete_ordered_creator_grid(self):
        uid = "MS4wLjABverified"
        def entry(index, id_, timestamp, pinned=False):
            return {"index": index, "id": id_, "kind": "video", "href": f"/video/{id_}",
                    "pinned": pinned, "author_uid": uid, "create_time": timestamp,
                    "title": "real title", "cover": "https://cover.example/image"}
        items = [entry(0, "7685362553472801187", 1789387910, True),
                 entry(1, "7698262666594409448", 1792391455, True),
                 entry(2, "7708952000079301775", 1794880256),
                 entry(3, "7708763588010587776", 1794836388),
                 entry(4, "7706497063014957027", 1794308672)]
        manifest = {"source": "signed Chrome profile grid + pinned Douyin detail API",
                    "sec_uid": uid, "displayed_total": 5,
                    "terminal": {"has_more": False, "cursor": "1794308672000"}, "items": items}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "works.json"
            def load():
                path.write_text(json.dumps(manifest))
                return enumerate_creator_export(uid, path)
            self.assertEqual(len(load()), 5)
            third_pin = entry(2, "7699262666594409449", 1793391455, True)
            items.insert(2, third_pin)
            for index, item in enumerate(items):
                item["index"] = index
            manifest["displayed_total"] = 6
            self.assertEqual(len(load()), 6)
            items[4]["pinned"] = True
            with self.assertRaisesRegex(RuntimeError, "Unexpected pinned"):
                load()
            items[4]["pinned"] = False
            items.pop(2)
            for index, item in enumerate(items):
                item["index"] = index
            manifest["displayed_total"] = 5
            manifest["terminal"]["has_more"] = True
            with self.assertRaisesRegex(RuntimeError, "pagination"):
                load()
            manifest["terminal"]["has_more"] = False
            items[3]["create_time"] = 1794900000
            with self.assertRaisesRegex(RuntimeError, "descending"):
                load()
            items[3]["create_time"] = 1794836388
            items[4]["author_uid"] = "other creator"
            with self.assertRaisesRegex(RuntimeError, "invalid work"):
                load()
            items[4]["author_uid"] = uid
            items.pop()
            with self.assertRaisesRegex(RuntimeError, "pagination"):
                load()

    def test_local_cli_enriches_before_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = {"video_id": "7708763588010587776", "transcript": "原文",
                      "segments": [{"start_ms": 0, "end_ms": 1000, "text": "字幕"}]}
            with patch("cli.fetch_publish_detail", return_value={"video_id": result["video_id"],
                    "create_time": 1794836388, "title": "样例", "author": "作者"}), \
                 patch("cli.fetch_local", return_value=(result, root / "scratch")):
                (root / "scratch").mkdir()
                response = subtitle("https://www.douyin.com/video/7708763588010587776", provider="local",
                                    output=root, upstream=root, python="python")
            artifact = Path(response["file"])
            self.assertEqual(artifact.name, "1116_20261116_213948_7708763588010587776_字幕.md")
            self.assertIn("2026-11-16T21:39:48+08:00", artifact.read_text())
            self.assertFalse((root / "scratch").exists())

    def test_provider_labels_distinguish_sources(self):
        local = {"video_id": "7708763588010587776", "provider": "local/faster-whisper",
                 "model": "faster-whisper small"}
        web = {"video_id": "7708763588010587776", "provider": "goodgoodtools"}
        self.assertEqual(provider_label(web), "goodgoodtools (web subtitle extraction)")
        self.assertIn("lucky-Luor/bilibili-douyin-notes", provider_label(local))
        self.assertIn("faster-whisper small", provider_label(local))
        with tempfile.TemporaryDirectory() as directory:
            for result in (local, web):
                result = {**result, "transcript": "原文", "published_at": "2026-11-16T21:39:48+08:00",
                          "published_source": "Douyin detail create_time",
                          "segments": [{"start_ms": 0, "end_ms": 1000, "text": "字幕"}]}
                target = save(result, "https://www.douyin.com/video/7708763588010587776", Path(directory), overwrite=True)
                text = target.read_text()
                raw = json.loads((target.with_suffix(".raw.json")).read_text())
                self.assertIn(f"- Provider: {provider_label(result)}", text)
                self.assertEqual(raw["result"]["provider_label"], provider_label(result))

    def test_cli_default_dispatches_local_without_web_probe(self):
        url = "https://www.douyin.com/video/7708763588010587776"
        with tempfile.TemporaryDirectory() as directory, \
             patch("cli.fetch_publish_detail", return_value={"video_id": "7708763588010587776",
                   "create_time": 1794836388, "title": "样例", "author": "作者"}) as detail, \
             patch("cli.fetch_local", side_effect=RuntimeError("ASR unavailable")) as local, \
             patch("goodgoodtools_provider.fetch_goodgoodtools", side_effect=AssertionError("web probe forbidden")) as web:
            with self.assertRaisesRegex(RuntimeError, "ASR unavailable"):
                subtitle(url, output=Path(directory), upstream=Path(directory), python="python")
        detail.assert_called_once()
        local.assert_called_once()
        web.assert_not_called()

    def test_cli_main_defaults_local(self):
        url = "https://www.douyin.com/video/7708763588010587776"
        with patch("sys.argv", ["cli.py", url, "--upstream", "/pinned", "--output", "/tmp/subtitles"]), \
             patch("cli.subtitle", return_value={"video_id": "7708763588010587776"}) as dispatch:
            from cli import main
            main()
        self.assertEqual(dispatch.call_args.kwargs["provider"], "local")
        self.assertEqual(dispatch.call_args.kwargs["upstream"], Path("/pinned"))

    def test_batch_default_dispatches_local_without_web_probe(self):
        tz = ZoneInfo("Asia/Shanghai")
        vid = "7708763588010587776"
        work = {"aweme_id": vid, "create_time": int(datetime(2026, 11, 16, 21, 39, 48, tzinfo=tz).timestamp()),
                "desc": "source", "item_title": "市场研判"}
        rows = [{"x": 0.5, "y": 0.5, "h": 0.2, "text": "市场研判"}]
        with tempfile.TemporaryDirectory() as directory, \
             patch("batch.datetime", self.NovemberClock), \
             patch("batch.enumerate_creator_export", return_value=[work]), \
             patch("batch.cover_ocr", return_value=("市场研判", "https://cover.example/image", rows)), \
             patch("batch.load_whitelist", return_value=["市场研判"]), \
             patch("batch.subtitle", side_effect=RuntimeError("ASR unavailable")) as local, \
             patch("goodgoodtools_provider.fetch_goodgoodtools_batch", side_effect=AssertionError("web batch forbidden")) as web:
            report = batch("MS4wLjABverified", output=Path(directory), upstream=Path(directory),
                           works_json=Path(directory) / "manifest.json")
        self.assertEqual(report["results"][0]["status"], "error")
        self.assertIn("ASR unavailable", report["results"][0]["error"])
        self.assertEqual(local.call_args.kwargs["provider"], "local")
        self.assertEqual(local.call_args.kwargs["published_at"], "2026-11-16T21:39:48+08:00")
        web.assert_not_called()

    def test_batch_main_defaults_local(self):
        with patch("sys.argv", ["batch.py", "transcribe", "MS4wLjABverified", "--upstream", "/pinned",
                                "--works-json", "/manifest.json", "--output", "/tmp/subtitles"]), \
             patch("batch.batch", return_value={"results": []}) as dispatch:
            from batch import main
            main()
        self.assertEqual(dispatch.call_args.kwargs["provider"], "local")
        self.assertEqual(dispatch.call_args.kwargs["upstream"], Path("/pinned"))

    def test_local_default_requires_pinned_upstream(self):
        url = "https://www.douyin.com/video/7708763588010587776"
        with tempfile.TemporaryDirectory() as directory, \
             patch("goodgoodtools_provider.fetch_goodgoodtools", side_effect=AssertionError("web forbidden")) as web:
            with self.assertRaisesRegex(ValueError, "pinned checkout required"):
                subtitle(url, output=Path(directory))
            with self.assertRaisesRegex(ValueError, "pinned ASR checkout required"):
                batch("MS4wLjABverified", output=Path(directory), works_json=Path(directory) / "manifest.json")
        web.assert_not_called()

    def test_auto_probe_readonly_then_local_then_advisory(self):
        url = "https://www.douyin.com/video/7708763588010587776"
        with patch("cli.fetch_publish_detail", return_value={"video_id": "7708763588010587776",
                 "create_time": 1794836388, "title": "样例", "author": "作者"}), \
             patch("goodgoodtools_provider.fetch_goodgoodtools", side_effect=RuntimeError("no completed result")) as probe, \
             patch("cli.fetch_local", side_effect=RuntimeError("local failed")):
            with self.assertRaisesRegex(RuntimeError, "local ASR failed"):
                subtitle(url, provider="auto", output=Path(tempfile.mkdtemp()), upstream=Path(tempfile.mkdtemp()), python="python")
        self.assertEqual(probe.call_args.kwargs["submit"], False)

    def test_auto_uses_completed_probe_without_local(self):
        url = "https://www.douyin.com/video/7708763588010587776"
        result = {"video_id": "7708763588010587776", "transcript": "原文", "provider": "goodgoodtools",
                  "segments": [{"start_ms": 0, "end_ms": 1000, "text": "字幕"}]}
        with tempfile.TemporaryDirectory() as directory, \
             patch("cli.fetch_publish_detail", return_value={"video_id": result["video_id"],
                 "create_time": 1794836388, "title": "样例", "author": "作者"}), \
             patch("goodgoodtools_provider.fetch_goodgoodtools", return_value=result) as probe, \
             patch("cli.fetch_local", side_effect=AssertionError("local must not run")):
            response = subtitle(url, provider="auto", output=Path(directory), upstream=Path(directory), python="python")
        self.assertEqual(probe.call_args.kwargs["submit"], False)
        self.assertEqual(response["attempts"][-1]["provider"], "goodgoodtools")

class EnrichmentTests(unittest.TestCase):
    def test_reuses_only_validated_details_for_fresh_complete_grid(self):
        uid = "MS4wLjABverified"
        ids = [str(7708763588010587776 + n) for n in range(5)]
        def card(index):
            video_id = ids[index]
            return {"index": index, "id": video_id, "kind": "video", "pinned": index < 2,
                    "href": f"/video/{video_id}", "title": f"Fresh {index}", "cover": "https://cover.example/image"}
        def manifest(entries):
            return {"sec_uid": uid, "source": "signed Chrome profile grid + pinned Douyin detail API",
                    "terminal": {"has_more": False, "cursor": "terminal-cursor"},
                    "displayed_total": len(entries), "items": entries}
        old = manifest([{**card(i), "create_time": 1000 - i, "author_uid": uid} for i in range(4)])
        fresh = manifest([card(i) for i in range(5)])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cards_file, reuse_file = root / "cards.json", root / "old.json"
            cards_file.write_text(json.dumps(fresh))
            reuse_file.write_text(json.dumps(old))
            fetch = unittest.mock.Mock(return_value={"aweme_id": ids[4], "author": {"sec_uid": uid},
                                                    "create_time": 996})
            with patch("enrich_browser_export.subprocess.run", return_value=SimpleNamespace(stdout="59fadaae2eea040bfeb578c541e27782115cb1fb\n")), \
                 patch.dict(sys.modules, {"douyin_fetch": SimpleNamespace(fetch_aweme_detail=fetch)}):
                result = enrich(cards_file, root, reuse_file)
                fetch.assert_called_once_with(ids[4])
                self.assertEqual(result["displayed_total"], 5)
                self.assertEqual(result["items"][0]["title"], "Fresh 0")
                self.assertEqual(result["items"][4]["create_time"], 996)
                old["items"][0]["author_uid"] = "wrong-creator"
                reuse_file.write_text(json.dumps(old))
                fetch.reset_mock()
                with self.assertRaisesRegex(RuntimeError, "invalid work"):
                    enrich(cards_file, root, reuse_file)
                fetch.assert_not_called()
                fresh["displayed_total"] = 4
                cards_file.write_text(json.dumps(fresh))
                with self.assertRaisesRegex(ValueError, "Incomplete signed-browser"):
                    enrich(cards_file, root, reuse_file)
                fetch.assert_not_called()

    def test_existing_output_rejected_before_enrichment(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "existing.json"
            output.write_text("unchanged")
            with patch.object(sys, "argv", ["enrich_browser_export.py", "--cards-json", "missing.json",
                                            "--upstream", "missing", "--output", str(output)]), \
                 patch("enrich_browser_export.enrich", side_effect=AssertionError("must not enrich")):
                with self.assertRaises(FileExistsError):
                    enrich_main()
            self.assertEqual(output.read_text(), "unchanged")


if __name__ == "__main__":
    unittest.main()
