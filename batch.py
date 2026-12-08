"""Fail-closed creator enumeration and five-natural-day batch processing."""
from __future__ import annotations

import argparse
import atexit
import hashlib
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sys
import time
from PIL import Image, ImageOps
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from cli import subtitle
from core import CANONICAL, find_existing_subtitle

import subprocess
WHITELIST_PATH = Path(__file__).resolve().parent / "whitelist"


def load_whitelist(path: Path = WHITELIST_PATH) -> list[str] | None:
    """Return whitelist keywords, or None when the file is absent (all allowed)."""
    if not path.is_file():
        return None
    keywords = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return keywords or None


def whitelist_match(title: str, keywords: list[str] | None) -> tuple[bool, list[str]]:
    if keywords is None:
        return True, []
    matched = [keyword for keyword in keywords if keyword and keyword in title]
    return bool(matched), matched

import tempfile
SHANGHAI = ZoneInfo("Asia/Shanghai")

SIGNED_CREATOR_SCRIPT = '''import hashlib,json,random,secrets,sys,time
sys.path.insert(0,sys.argv[1])
import douyin_fetch as d
uid=sys.argv[2];limit=int(sys.argv[3]);ttwid=d.get_ttwid()
token="".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(38))+"=="
fp=d.gen_verify_fp();uifid=secrets.token_hex(25)
cursor=0;seen=set();works=[]
for _ in range(limit):
    if cursor in seen: raise RuntimeError("Repeated pagination cursor")
    seen.add(cursor)
    params={"device_platform":"webapp","aid":"6383","channel":"channel_pc_web","pc_client_type":"1","version_code":"290100","version_name":"29.1.0","cookie_enabled":"true","screen_width":"1920","screen_height":"1080","browser_language":"zh-CN","browser_platform":"Win32","browser_name":"Chrome","browser_version":"130.0.0.0","browser_online":"true","engine_name":"Blink","engine_version":"130.0.0.0","os_name":"Windows","os_version":"10","cpu_core_num":"12","device_memory":"8","platform":"PC","downlink":"10","effective_type":"4g","round_trip_time":"0","msToken":token,"sec_user_id":uid,"max_cursor":str(cursor),"count":"20"}
    pairs=list(params.items())+[("a_bogus",d.ABogus().get_value(params)),("verifyFp",fp),("fp",fp)]
    stamp=str(int(time.time()));pairs += [("uifid",uifid),("timestamp",stamp)]
    pre=d.encode_pairs(pairs);sig=hashlib.md5(f"{uifid}_{stamp}_{d.WEB_SIGN_SALT}_{pre}".encode()).hexdigest()
    url=f"https://www.douyin.com/aweme/v1/web/aweme/post/?{pre}&x-secsdk-web-signature={sig}"
    headers={"User-Agent":d.UA,"Referer":f"https://www.douyin.com/user/{uid}","Accept":"application/json, text/plain, */*","Cookie":f"ttwid={ttwid}; msToken={token}; s_v_web_id={fp}; UIFID_TEMP={uifid}","uifid":uifid,"x-secsdk-web-signature":sig,"x-secsdk-web-expire":stamp}
    with d.http(url,headers=headers) as response: data=json.load(response)
    if data.get("status_code") != 0 or not isinstance(data.get("aweme_list"),list): raise RuntimeError(f"Creator API rejected page {len(seen)}: status={data.get('status_code')} aweme_list_present={isinstance(data.get('aweme_list'),list)}")
    for item in data["aweme_list"]:
        if item.get("author",{}).get("sec_uid") != uid: raise RuntimeError("Creator identity mismatch")
        works.append(item)
    if not data.get("has_more"):
        print(json.dumps(works,ensure_ascii=False));break
    next_cursor=data.get("max_cursor")
    if not isinstance(next_cursor,int) or next_cursor <= cursor: raise RuntimeError("Non-advancing pagination cursor")
    cursor=next_cursor
else: raise RuntimeError("Pagination limit reached")
'''


def enumerate_creator(sec_uid: str, *, upstream: Path, python: str = sys.executable, max_pages: int = 100) -> list[dict]:
    """Use the reviewed upstream signing module; reject incomplete pagination."""
    if not re.fullmatch(r"MS4wLjAB[\w-]+", sec_uid):
        raise ValueError("Verified creator sec_uid required")
    from local_provider import UPSTREAM_REV
    revision = subprocess.run(["git", "-C", str(upstream), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    if revision != UPSTREAM_REV:
        raise ValueError("Unreviewed Douyin signing source")
    process = subprocess.run([python, "-c", SIGNED_CREATOR_SCRIPT, str(upstream.resolve() / "scripts"), sec_uid, str(max_pages)],
                             capture_output=True, text=True, timeout=max_pages * 60 + 30, check=False)
    if process.returncode:
        raise RuntimeError(f"Creator enumeration failed: {process.stderr[-700:]}")
    try:
        works = json.loads(process.stdout.splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise RuntimeError("Creator enumeration returned no complete work list") from exc
    if not isinstance(works, list):
        raise RuntimeError("Invalid creator works response")
    return works

NODE_ENUMERATOR = r'''
const { chromium } = require('playwright-core');
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
(async () => {
  const browser = await chromium.connectOverCDP(input.endpoint);
  const context = browser.contexts()[0];
  if (!context) throw Error('CDP browser has no signed-in context');
  const page = await context.newPage();
  const pages = [], errors = [];
  page.on('response', async response => {
    if (!response.url().includes('/aweme/v1/web/aweme/post/')) return;
    try {
      const data = await response.json();
      if (response.status() !== 200 || data.status_code !== 0 || !Array.isArray(data.aweme_list))
        errors.push(`Post-list rejected: HTTP ${response.status()}`);
      else pages.push(data);
    } catch (error) { errors.push(`Post-list unreadable: ${error.message}`); }
  });
  await page.route('**/*', route => route.request().resourceType() === 'media' ? route.abort() : route.continue());
  try {
    await page.goto(`https://www.douyin.com/user/${input.sec_uid}`, {waitUntil:'domcontentloaded', timeout:45000});
    const seen = new Set(), works = [];
    let processed = 0, stalled = 0;
    for (let n = 0; n < input.max_pages; n++) {
      await page.waitForTimeout(1000);
      if (errors.length) throw Error(errors[errors.length - 1]);
      const before = processed;
      while (processed < pages.length) {
        const data = pages[processed++], cursor = data.max_cursor;
        if (!Number.isInteger(cursor) || seen.has(cursor)) throw Error('Pagination cursor missing/repeated');
        seen.add(cursor);
        for (const item of data.aweme_list) {
          if (item.author?.sec_uid !== input.sec_uid) throw Error('Creator identity mismatch');
          works.push(item);
        }
        if (!data.has_more) { console.log(JSON.stringify(works)); return; }
      }
      stalled = processed === before ? stalled + 1 : 0;
      if (stalled >= 12) throw Error('Creator pagination stalled; incomplete');
      await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
      await page.mouse.wheel(0, 1200);
    }
    throw Error('Creator pagination limit reached; incomplete');
  } finally { await page.close(); await browser.close(); }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
'''


def enumerate_creator_cdp(sec_uid: str, endpoint: str, *, max_pages: int = 100) -> list[dict]:
    """Read signed creator responses using installed Node playwright-core."""
    if not re.fullmatch(r"MS4wLjAB[\w-]+", sec_uid):
        raise ValueError("Verified creator sec_uid required")
    process = subprocess.run(["node", "-e", NODE_ENUMERATOR],
                             input=json.dumps({"sec_uid": sec_uid, "endpoint": endpoint, "max_pages": max_pages}),
                             text=True, capture_output=True, timeout=max_pages + 65, check=False)
    if process.returncode:
        raise RuntimeError(f"Authenticated creator enumeration failed: {process.stderr[-700:]}")
    works = json.loads(process.stdout)
    if not isinstance(works, list):
        raise RuntimeError("Creator enumerator returned no work list")
    return works


VISION_SOURCE = r'''
import Foundation
import Vision
import AppKit
let url = URL(fileURLWithPath: CommandLine.arguments[1])
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.recognitionLanguages = ["zh-Hans", "en-US"]
try VNImageRequestHandler(url: url).perform([request])
for item in request.results ?? [] {
    if let candidate = item.topCandidates(1).first {
        print("\(item.boundingBox.origin.x)\t\(item.boundingBox.origin.y)\t\(candidate.string)")
    }
}
'''
_VISION_DIR: tempfile.TemporaryDirectory[str] | None = None


def vision_executable() -> Path:
    global _VISION_DIR
    if _VISION_DIR is None:
        directory = tempfile.TemporaryDirectory(prefix="douyin-vision-")
        source = Path(directory.name) / "ocr.swift"
        executable = Path(directory.name) / "ocr"
        source.write_text(VISION_SOURCE, encoding="utf-8")
        compile_result = subprocess.run(["swiftc", str(source), "-o", str(executable)],
                                        text=True, capture_output=True, timeout=120, check=False)
        if compile_result.returncode:
            directory.cleanup()
            raise RuntimeError(f"Vision OCR compilation failed: {compile_result.stderr[-500:]}")
        _VISION_DIR = directory
        atexit.register(directory.cleanup)
    return Path(_VISION_DIR.name) / "ocr"



RAPID_OCR_SCRIPT = '''import sys
from rapidocr_onnxruntime import RapidOCR
result, _ = RapidOCR()(sys.argv[1])
for box, text, _score in result or []:
    xs = [point[0] for point in box]
    ys = [point[1] for point in box]
    height = (max(ys) - min(ys)) / float(sys.argv[3])
    print(f"{sum(xs) / len(xs) / float(sys.argv[2])}\t{sum(ys) / len(ys) / float(sys.argv[3])}\t{height}\t{text}")
'''


def cover_ocr(item: dict, cache: dict[str, list[dict]] | None = None) -> tuple[str, str, list[dict]]:
    cover = item.get("video", {}).get("cover") or item.get("cover") or {}
    urls = cover.get("url_list") if isinstance(cover, dict) else None
    if not urls or not isinstance(urls[0], str):
        raise ValueError(f"Work {item.get('aweme_id')} lacks cover image URL for OCR")
    url = urls[0]
    if not url.startswith("https://"):
        raise ValueError("Cover image must have HTTPS URL")
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as response:
        image = response.read(8 * 1024 * 1024 + 1)
    if not image or len(image) > 8 * 1024 * 1024:
        raise ValueError("Missing or oversized cover image")
    digest = "ocr-autocontrast-3x-v1:" + hashlib.sha256(image).hexdigest()
    if cache is not None and digest in cache:
        observations = cache[digest]
        if (isinstance(observations, list) and observations
                and all(isinstance(row, dict) and isinstance(row.get("text"), str) and row["text"].strip()
                        and all(isinstance(row.get(axis), (int, float)) and -0.05 <= row[axis] <= 1.05
                                for axis in ("x", "y"))
                        and (row.get("h") is None or isinstance(row["h"], (int, float)) and 0 <= row["h"] <= 1.05)
                        for row in observations)):
            return "\n".join(row["text"] for row in observations), url, observations
    with tempfile.TemporaryDirectory(prefix="douyin-cover-") as directory:
        image_path = Path(directory) / "cover.image"
        image_path.write_bytes(image)
        try:
            with Image.open(image_path) as source:
                source.convert("RGB")
        except Exception as exc:
            raise ValueError("Cover image is not a decodable OCR source") from exc
        with Image.open(image_path) as source:
            prepared = ImageOps.autocontrast(source.convert("RGB"))
            prepared = prepared.resize((prepared.width * 3, prepared.height * 3), Image.LANCZOS)
            image_path = Path(directory) / "cover.prepared.jpg"
            prepared.save(image_path, quality=95)
        external = os.environ.get("DOUYIN_VISION_OCR")
        rapid_python = os.environ.get("DOUYIN_OCR_PYTHON")
        if external:
            executable = Path(external)
            result = subprocess.run([str(executable), str(image_path)], text=True,
                                    capture_output=True, timeout=90, check=False)
        elif rapid_python:
            result = subprocess.run([rapid_python, "-c", RAPID_OCR_SCRIPT, str(image_path),
                                     str(prepared.width), str(prepared.height)],
                                    text=True, capture_output=True, timeout=120, check=False)
        else:
            result = subprocess.run([str(vision_executable()), str(image_path)], text=True,
                                    capture_output=True, timeout=90, check=False)
    if result.returncode:
        raise RuntimeError(f"Cover Vision OCR failed (exit {result.returncode}): {result.stderr[-500:]}")
    observations = []
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) == 3:
            x_field, y_field, height, text = fields[0], fields[1], None, fields[2]
        elif len(fields) == 4 and rapid_python:
            x_field, y_field, height, text = fields
        else:
            raise ValueError("Cover OCR lacks text geometry")
        try:
            x, y = float(x_field), float(y_field)
        except ValueError as exc:
            raise ValueError("Cover OCR has invalid coordinates") from exc
        if rapid_python:
            y = 1.0 - y
        if not -0.05 <= x <= 1.05 or not -0.05 <= y <= 1.05 or not text.strip():
            raise ValueError(f"Cover OCR has invalid observation: {line[:120]}")
        observations.append({"x": x, "y": y, "h": None if height is None else float(height), "text": text.strip()})
    if cache is not None and observations:
        cache[digest] = observations
    return "\n".join(row["text"] for row in observations), url, observations


def _han_ratio(text: str) -> float:
    characters = [char for char in text if not char.isspace()]
    if not characters:
        return 0.0
    return sum("\u4e00" <= char <= "\u9fff" for char in characters) / len(characters)


def _headline_line(text: str) -> str:
    return text.strip(" •·√vV，。！？!?,:：")


def _headline_candidate(text: str) -> bool:
    characters = [char for char in text if not char.isspace()]
    han = sum("\u4e00" <= char <= "\u9fff" for char in characters)
    return bool(characters) and 3 <= han <= 12 and han / len(characters) >= 0.85


def _large_headline_row(row: dict) -> bool:
    text = _headline_line(row["text"])
    han = sum("\u4e00" <= char <= "\u9fff" for char in text)
    height = row.get("h")
    if height is None:
        return _headline_candidate(text)
    return (_headline_candidate(text) and height >= 0.05) or (han >= 2 and height >= 0.15)




def cover_headline(observations: list[dict]) -> tuple[str | None, str, dict | None]:
    """Return the full visible cover title: label-anchored or height-filtered headline cluster."""
    anchor = None
    for label in ("市场研判", "数据证伪"):
        anchor = next((row for row in observations if label in row["text"]), None)
        if anchor:
            break
    source = "explicit cover label" if anchor else None
    if anchor is None:
        candidates = []
        for row in observations:
            if (0.20 <= row["y"] <= 0.85 and 0.05 <= row["x"] <= 0.75
                    and _large_headline_row(row)):
                candidates.append((abs(row["y"] - 0.55), row["x"], row))
        if not candidates:
            return None, "unreadable headline", None
        anchor = min(candidates)[-1]
        source = "prominent cover headline"
    lines = sorted((row for row in observations
                    if 0.15 <= row["y"] <= 0.85 and 0.05 <= row["x"] <= 0.80
                    and _large_headline_row(row)),
                   key=lambda row: row["y"], reverse=True)
    clusters: list[list[dict]] = []
    for row in lines:
        for cluster in clusters:
            if any(abs(row["y"] - other["y"]) <= 0.45 and abs(row["x"] - other["x"]) <= 0.35
                   for other in cluster):
                cluster.append(row)
                break
        else:
            clusters.append([row])
    cluster = next((cluster for cluster in clusters if anchor in cluster), [anchor])
    title_rows = sorted(cluster, key=lambda row: row["y"], reverse=True)
    title = " ".join(_headline_line(row["text"]) for row in title_rows)
    return title or None, source, anchor


def select_works(works: list[dict], *, today: datetime, days: int = 5, cover_pattern: str | None = None,
                 whitelist: list[str] | None = None, ocr_cache: dict[str, list[dict]] | None = None) -> tuple[list[dict], list[dict]]:
    if days < 1:
        raise ValueError("--days must be positive")
    local_today = today.astimezone(SHANGHAI).date()
    beginning = local_today - timedelta(days=days - 1)
    selected, skipped, ids = [], [], set()
    for item in works:
        video_id = str(item.get("aweme_id") or "")
        if not re.fullmatch(r"\d{15,}", video_id):
            raise RuntimeError("Work without a valid video ID; incomplete listing")
        if video_id in ids:
            skipped.append({"video_id": video_id, "reason": "duplicate"})
            continue
        ids.add(video_id)
        created = item.get("create_time")
        if not isinstance(created, int) or created <= 0:
            raise RuntimeError(f"Work {video_id} lacks trusted publish timestamp")
        published = datetime.fromtimestamp(created, SHANGHAI)
        if not beginning <= published.date() <= local_today:
            skipped.append({"video_id": video_id, "reason": "outside publish date window (including old pinned work)"})
            continue
        if item.get("kind") == "note":
            skipped.append({"video_id": video_id, "reason": "note (not a video)", "published_at": published.isoformat()})
            continue
        cover_text, cover_url, observations = cover_ocr(item, ocr_cache)
        if not cover_text:
            raise ValueError(f"Cover OCR returned no text for {video_id}")
        cover_type, cover_type_source, cover_type_observation = cover_headline(observations)
        if cover_pattern and not re.search(cover_pattern, cover_text):
            skipped.append({"video_id": video_id, "reason": "cover OCR text filter", "cover_text": cover_text, "cover_url": cover_url})
            continue
        source_title = (item.get("item_title") or item.get("desc") or "").strip()
        if not source_title:
            raise ValueError(f"Work {video_id} has no source title")
        title = cover_type or "未知"
        allowed, matched = whitelist_match(title, whitelist)
        selected.append({"video_id": video_id, "title": title, "source_title": source_title,
                         "published_at": published.isoformat(),
                         "cover_text": cover_text, "cover_type": cover_type, "cover_type_source": cover_type_source,
                         "cover_type_observation": cover_type_observation, "cover_observations": observations,
                         "cover_url": cover_url, "url": CANONICAL.format(video_id),
                         "whitelist_allowed": allowed, "whitelist_matched": matched})
    return selected, skipped


def enumerate_creator_export(sec_uid: str, source: Path) -> list[dict]:
    """Accept only a complete signed-profile grid enriched with verified detail metadata."""
    return validate_creator_export(sec_uid, json.loads(source.read_text(encoding="utf-8")))


def validate_creator_export(sec_uid: str, manifest: dict) -> list[dict]:
    entries = manifest.get("items")
    if (manifest.get("sec_uid") != sec_uid or manifest.get("source") != "signed Chrome profile grid + pinned Douyin detail API"
            or manifest.get("terminal", {}).get("has_more") is not False
            or not manifest.get("terminal", {}).get("cursor")
            or not isinstance(entries, list) or not entries
            or manifest.get("displayed_total") != len(entries)):
        raise RuntimeError("Browser creator export lacks complete pagination evidence")
    works, ids, previous, seen_unpinned = [], set(), None, False
    for index, entry in enumerate(entries):
        video_id = entry.get("id")
        created = entry.get("create_time")
        if (entry.get("index") != index or not isinstance(video_id, str)
                or not re.fullmatch(r"\d{15,}", video_id) or video_id in ids
                or entry.get("author_uid") != sec_uid or not isinstance(created, int) or created <= 0
                or entry.get("kind") not in ("video", "note")
                or entry.get("href", "").split("?")[0].rstrip("/") != f"//www.douyin.com/{entry['kind']}/{video_id}"
                   and entry.get("href", "").split("?")[0].rstrip("/") != f"/{entry['kind']}/{video_id}"):
            raise RuntimeError(f"Browser export has invalid work at index {index}")
        if entry.get("pinned"):
            if seen_unpinned:
                raise RuntimeError("Unexpected pinned work inside chronological grid")
        else:
            seen_unpinned = True
            if previous is not None and created >= previous:
                raise RuntimeError("Browser export is not strictly descending after pinned works")
            previous = created
        ids.add(video_id)
        title = entry.get("title")
        cover = entry.get("cover")
        if not isinstance(title, str) or not title.strip() or not isinstance(cover, str) or not cover.startswith("https://"):
            raise RuntimeError(f"Browser export lacks title or cover at index {index}")
        works.append({"aweme_id": video_id, "create_time": created, "item_title": title,
                      "kind": entry["kind"], "video": {"cover": {"url_list": [cover]}}})
    if len(works) < 3 or not entries[0].get("pinned") or not seen_unpinned:
        raise RuntimeError("Browser export lacks a leading pinned work or chronological grid")
    if sec_uid == "MS4wLjABAAAAHwe0CgM38CCjWMNxHSvkydtX5zlrG38YoPTtrvkX7bRzlN2xJje0cqecaY-1jSay" and "7708763588010587776" not in ids:
        raise RuntimeError("Browser export omits verified recent creator work")
    return works


def _select_and_list(sec_uid: str, works: list[dict], *, output: Path,
                     days: int = 5, cover_pattern: str | None = None) -> dict:
    whitelist = load_whitelist()
    cache_path = output / "_tempfile" / "cover_ocr_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}
    if not isinstance(cache, dict):
        raise ValueError("Invalid cover OCR cache")
    selected, skipped = select_works(works, today=datetime.now(SHANGHAI), days=days,
                                     cover_pattern=cover_pattern, whitelist=whitelist, ocr_cache=cache)
    report = {"sec_uid": sec_uid, "pagination_complete": True, "enumerated": len(works),
              "whitelist": whitelist, "selected": selected, "skipped": skipped}
    output.mkdir(parents=True, exist_ok=True)
    staging = output / "_tempfile"
    staging.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=staging, delete=False) as temporary:
        json.dump(cache, temporary, ensure_ascii=False)
    os.replace(temporary.name, cache_path)
    if selected:
        newest = max(datetime.fromisoformat(item["published_at"]) for item in selected)
        target = staging / f"{newest:%m%d_%Y%m%d}_作品清单.md"
        lines = ["# 作品清单", "", f"账号 ID：{sec_uid}", f"最近自然日：{days}；时区：Asia/Shanghai", "",
                 "分页完整：是", "", "| 标题（封面可见标题） | 视频链接 | 发布时间 | 白名单 |",
                 "| --- | --- | --- | --- |"]
        for item in selected:
            title = item["title"].replace("|", "\\|").replace("\n", " ")
            marker = "✅允许" if item["whitelist_allowed"] else "⛔禁止"
            lines.append(f"| {title} | {item['url']} | {item['published_at']} | {marker} |")
        target.write_text("\n".join(lines), encoding="utf-8")
        report["file"] = str(target)
    report_path = staging / f"{sec_uid}_作品清单.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["report_file"] = str(report_path)
    return report


def _enumerate(sec_uid: str, *, works_json: Path | None, cdp_url: str | None,
               upstream: Path | None, python: str) -> list[dict]:
    if works_json:
        return enumerate_creator_export(sec_uid, works_json)
    if cdp_url:
        return enumerate_creator_cdp(sec_uid, cdp_url)
    return enumerate_creator(sec_uid, upstream=upstream, python=python)


def list_works(sec_uid: str, *, output: Path, upstream: Path | None, python: str,
               days: int = 5, cover_pattern: str | None = None, cdp_url: str | None = None,
               works_json: Path | None = None) -> dict:
    if works_json and (cdp_url or upstream):
        raise ValueError("--works-json cannot be mixed with other enumeration sources")
    if not works_json and not cdp_url and upstream is None:
        raise ValueError("--upstream, --cdp-url or --works-json required for listing")
    started = time.perf_counter()
    works = _enumerate(sec_uid, works_json=works_json, cdp_url=cdp_url, upstream=upstream, python=python)
    enumeration_seconds = time.perf_counter() - started
    started = time.perf_counter()
    report = _select_and_list(sec_uid, works, output=output, days=days, cover_pattern=cover_pattern)
    report["stage_seconds"] = {"enumeration": round(enumeration_seconds, 3),
                               "cover_listing": round(time.perf_counter() - started, 3)}
    Path(report["report_file"]).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def batch(sec_uid: str, *, output: Path, provider: str = "local", upstream: Path | None = None,
          python: str = sys.executable, submit: bool | None = None, read_only: bool = False,
          cover_pattern: str | None = None, cdp_url: str | None = None, days: int = 5,
          works_json: Path | None = None, max_concurrency: int = 2, timeout: float = 300) -> dict:
    if works_json and cdp_url:
        raise ValueError("--works-json cannot be mixed with --cdp-url")
    if not works_json and not cdp_url and upstream is None:
        raise ValueError("--upstream, --cdp-url or --works-json required for transcription")
    if provider == "local" and upstream is None:
        raise ValueError("--upstream pinned ASR checkout required for local transcription")
    if submit is None:
        submit = provider == "goodgoodtools" and not read_only
    # works_json drives enumeration; upstream is used only by the local ASR provider.
    started = time.perf_counter()
    works = _enumerate(sec_uid, works_json=works_json, cdp_url=cdp_url, upstream=upstream, python=python)
    enumeration_seconds = time.perf_counter() - started
    started = time.perf_counter()
    report = _select_and_list(sec_uid, works, output=output, days=days, cover_pattern=cover_pattern)
    cover_seconds = time.perf_counter() - started
    transcription_seconds = 0.0
    queue_seconds = 0.0
    selected = report["selected"]
    results = []
    pending_urls = []
    pending_items = {}
    for item in selected:
        if not item["whitelist_allowed"]:
            results.append({**item, "status": "blocked",
                            "reason": "cover title lacks whitelist keyword"})
            continue
        video_id = item["video_id"]
        try:
            existing = find_existing_subtitle(video_id, item["published_at"], output)
        except ValueError as exc:
            results.append({**item, "status": "error", "error": f"existing artifact invalid: {exc}"})
            continue
        if existing is not None:
            results.append({**item, "status": "existing", **existing})
            continue
        if provider == "goodgoodtools" and submit:
            pending_urls.append(item["url"])
            pending_items[video_id] = item
            continue
        item_started = time.perf_counter()
        try:
            outcome = subtitle(item["url"], provider=provider, output=output, upstream=upstream,
                               python=python, submit=submit, read_only=read_only, published_at=item["published_at"])
            results.append({**item, "status": "ok", **outcome})
        except Exception as exc:
            results.append({**item, "status": "error", "error": str(exc)})
        transcription_seconds += time.perf_counter() - item_started
    if pending_urls:
        queue_started = time.perf_counter()
        from goodgoodtools_provider import fetch_goodgoodtools_batch
        try:
            outcomes = fetch_goodgoodtools_batch(pending_urls, submit=True, timeout=timeout,
                                                 max_concurrency=max_concurrency)
        except Exception as exc:
            for item in pending_items.values():
                results.append({**item, "status": "error", "error": f"concurrent GoodGoodTools batch failed: {exc}"})
        else:
            for video_id, outcome in outcomes.items():
                item = pending_items[video_id]
                if outcome["status"] != "ok":
                    results.append({**item, "status": "pending" if outcome["status"] == "pending" else "error",
                                    "error": outcome.get("error", "GoodGoodTools task not completed")})
                    continue
                result = outcome["result"]
                result["published_at"] = item["published_at"]
                result["published_source"] = "verified creator post-list create_time"
                try:
                    validate(result, video_id)
                    target = save(result, item["url"], output)
                    results.append({**item, "status": "ok", "video_id": video_id, "file": str(target),
                                    "attempts": [{"provider": "goodgoodtools", "status": "ok", "concurrent": True}]})
                except Exception as exc:
                    results.append({**item, "status": "error", "error": str(exc)})
        queue_seconds = time.perf_counter() - queue_started
    report["results"] = results
    report["stage_seconds"] = {"enumeration": round(enumeration_seconds, 3),
                               "cover_listing": round(cover_seconds, 3),
                               "transcription": round(transcription_seconds, 3),
                               "goodgoodtools_queue": round(queue_seconds, 3)}
    (output / "_tempfile" / f"{sec_uid}_batch.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    Path(report["report_file"]).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    modes = parser.add_subparsers(dest="mode", required=True)
    for name in ("list", "transcribe"):
        command = modes.add_parser(name)
        command.add_argument("sec_uid", help="Verified creator sec_uid, not nickname")
        command.add_argument("--output", required=True, type=Path)
        command.add_argument("--upstream", type=Path)
        command.add_argument("--python", default=sys.executable)
        command.add_argument("--days", type=int, default=5)
        command.add_argument("--cover-pattern", help="Filter actual cover OCR, not collection membership")
        command.add_argument("--cdp-url", help="Authenticated Chrome DevTools endpoint")
        command.add_argument("--works-json", type=Path,
                             help="Complete signed-browser export with verified detail metadata")
        if name == "transcribe":
            command.add_argument("--provider", choices=("local", "goodgoodtools", "auto"), default="local")
            command.add_argument("--read-only", action="store_true",
                                 help="Do not submit to GoodGoodTools; reuse only completed results")
            command.add_argument("--max-concurrency", type=int, default=2,
                                 help="Bounded GoodGoodTools pages in one browser context")
            command.add_argument("--timeout", type=float, default=300,
                                 help="Seconds for concurrent queue completion")
    args = parser.parse_args()
    try:
        common = {"output": args.output, "upstream": args.upstream, "python": args.python,
                  "days": args.days, "cover_pattern": args.cover_pattern, "cdp_url": args.cdp_url}
        if args.mode == "list":
            report = list_works(args.sec_uid, works_json=args.works_json, **common)
        else:
            report = batch(args.sec_uid, provider=args.provider, read_only=args.read_only,
                           max_concurrency=args.max_concurrency, timeout=args.timeout,
                           works_json=args.works_json, **common)
        print(json.dumps(report, ensure_ascii=False))
        if args.mode == "transcribe":
            bad = [item for item in report["results"] if item["status"] in ("error", "pending")]
            if bad:
                raise SystemExit(1)
    except Exception as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
