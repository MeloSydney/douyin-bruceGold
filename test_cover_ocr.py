import io
import unittest
from datetime import datetime
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from PIL import Image

from batch import cover_ocr, select_works


class CoverOcrReuseTests(unittest.TestCase):
    def test_only_identical_cover_bytes_reuse_observations(self):
        def image_bytes(color):
            buffer = io.BytesIO()
            Image.new("RGB", (10, 10), color).save(buffer, format="PNG")
            return buffer.getvalue()

        item = {"aweme_id": "7708763588010587776",
                "video": {"cover": {"url_list": ["https://cover.example/image"]}}}
        images = [image_bytes("red"), image_bytes("red"), image_bytes("blue")]
        cache = {}
        with patch("batch.urlopen", side_effect=lambda *_args, **_kwargs: io.BytesIO(images.pop(0))), \
             patch("batch.subprocess.run", side_effect=[
                 Mock(returncode=0, stdout="0.5\t0.5\t0.1\t市场研判\n", stderr=""),
                 Mock(returncode=0, stdout="0.5\t0.5\t0.1\t宝藏\n", stderr="")]) as runner, \
             patch.dict("batch.os.environ", {"DOUYIN_OCR_PYTHON": "python", "DOUYIN_VISION_OCR": ""}):
            first = cover_ocr(item, cache)
            self.assertEqual(cover_ocr(item, cache), first)
            self.assertEqual(cover_ocr(item, cache)[0], "宝藏")
        self.assertEqual(runner.call_count, 2)
        self.assertEqual(len(cache), 2)

    def test_whitelist_is_recomputed_from_cached_observations(self):
        item = {"aweme_id": "7708763588010587776", "desc": "source",
                "create_time": int(datetime(2026, 11, 23, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()),
                "video": {"cover": {"url_list": ["https://cover.example/image"]}}}
        cache = {}
        image = io.BytesIO()
        Image.new("RGB", (10, 10), "red").save(image, format="PNG")
        with patch("batch.urlopen", side_effect=lambda *_args, **_kwargs: io.BytesIO(image.getvalue())), \
             patch("batch.subprocess.run", return_value=Mock(
                 returncode=0, stdout="0.5\t0.5\t0.1\t市场研判\n", stderr="")) as runner, \
             patch.dict("batch.os.environ", {"DOUYIN_OCR_PYTHON": "python", "DOUYIN_VISION_OCR": ""}):
            allowed, _ = select_works([item], today=datetime(2026, 11, 23, tzinfo=ZoneInfo("Asia/Shanghai")),
                                      whitelist=["市场研判"], ocr_cache=cache)
            blocked, _ = select_works([item], today=datetime(2026, 11, 23, tzinfo=ZoneInfo("Asia/Shanghai")),
                                      whitelist=["宝藏"], ocr_cache=cache)
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(allowed[0]["title"], "市场研判")
        self.assertTrue(allowed[0]["whitelist_allowed"])
        self.assertFalse(blocked[0]["whitelist_allowed"])


if __name__ == "__main__":
    unittest.main()
