"""GoodGoodTools browser adapter.

Install Node.js and ``npm install --no-save playwright-core`` beside this file
(or set NODE_PATH to an existing playwright-core installation). Set
GOODGOODTOOLS_CHROME_PATH to an installed Chrome binary, e.g. on macOS:
``/Applications/Google Chrome.app/Contents/MacOS/Google Chrome``. Optional
GOODGOODTOOLS_CDP_URL attaches to a separate debugging-enabled Chrome. Otherwise
GOODGOODTOOLS_PROFILE is the persistent dedicated profile (default
~/.cache/goodgoodtools-chrome). A profile must not be opened simultaneously in
another Chrome process. ``submit=True`` authorizes sending the public URL only.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

import requests

SITE = "https://goodgoodtools.com/douyin-subtitle.html"
VIDEO = re.compile(r"(?:www\.)?douyin\.com/video/(\d{15,22})(?:[/?#]|$)")
STAMP = re.compile(r"^\[(\d{2}):(\d{2})(?:\.(\d{1,3}))?\s*-\s*(\d{2}):(\d{2})(?:\.(\d{1,3}))?\]\s*(.+)$")


def _video_id(url: str) -> str:
    match = VIDEO.search(url)
    if match:
        return match.group(1)
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not (parsed.hostname or "").endswith("douyin.com"):
        raise ValueError("Expected a Douyin video URL or short link")
    # A redirect resolves a share link; it does not load or play a video page.
    response = requests.get(url, allow_redirects=True, timeout=15, stream=True)
    try:
        match = VIDEO.search(response.url)
    finally:
        response.close()
    if not match:
        raise ValueError("Share link did not resolve to a single Douyin video")
    return match.group(1)


def _segments(lines: list[str] | str) -> list[dict]:
    if isinstance(lines, str):
        lines = lines.splitlines()
    result = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        match = STAMP.fullmatch(line)
        if not match:
            raise ValueError("Invalid timed subtitle line")
        a, b, c, d, e, f, text = match.groups()
        start = (int(a) * 60 + int(b)) * 1000 + int((c or "0").ljust(3, "0"))
        end = (int(d) * 60 + int(e)) * 1000 + int((f or "0").ljust(3, "0"))
        if int(b) >= 60 or int(e) >= 60 or end <= start or (result and start < result[-1]["end_ms"]):
            raise ValueError("Invalid or overlapping subtitle timestamps")
        result.append({"start_ms": start, "end_ms": end, "text": text})
    if not result:
        raise ValueError("No timed subtitles in result")
    return result


def _parse_result(video_id: str, task_url: str, title: str, raw: str, subtitle: str) -> dict:
    if _video_id(task_url) != video_id:
        raise ValueError("Queue result belongs to another video")
    segments = _segments(subtitle)
    return {
        "video_id": video_id,
        "title": title,
        "author": None,
        "published_at": None,
        "duration_ms": None,  # GoodGoodTools result does not expose video duration.
        "transcript": raw if raw and raw != "无内容" else " ".join(s["text"] for s in segments),
        "segments": segments,
        "source_url": SITE,
        "provider": "goodgoodtools",
    }


def fetch_goodgoodtools(url: str, *, submit: bool | None = None, read_only: bool = False,
                        timeout: float = 300) -> dict:
    """Read the matching browser task; default goodgoodtools submits unless read-only."""
    if submit is None:
        submit = not read_only
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    video_id = _video_id(url)
    process = subprocess.run(
        ["node", str(Path(__file__).with_name("goodgoodtools_browser.cjs"))],
        input=json.dumps({"video_id": video_id, "submit": submit, "timeout": timeout}),
        text=True,
        capture_output=True,
        timeout=timeout + 30,
        check=False,
    )
    if process.returncode:
        raise RuntimeError(process.stderr.strip() or "GoodGoodTools browser process failed")
    data = json.loads(process.stdout)
    if data.get("status") == "pending":
        raise LookupError(f"GoodGoodTools task not completed: {data.get('error', 'queue pending')}")
    if data.get("status") == "error":
        raise RuntimeError(data.get("error") or "GoodGoodTools task failed")
    return _parse_result(video_id, data["task_url"], data["title"], data["raw"], data["subtitle"])


def fetch_goodgoodtools_batch(urls: list[str], *, submit: bool = False, timeout: float = 300,
                              max_concurrency: int = 2) -> dict[str, dict]:
    """Submit/read multiple videos in one browser context with bounded pages.

    Returns ``{video_id: {"status": "ok"|"pending"|"error", ...}}``. Only
    ``ok`` entries contain completed subtitle payloads; pending/error entries
    must not be written as MD/raw.
    """
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    if not isinstance(max_concurrency, int) or max_concurrency < 1:
        raise ValueError("max_concurrency must be a positive integer")
    video_ids = []
    for url in urls:
        video_id = _video_id(url)
        if video_id in video_ids:
            raise ValueError(f"Duplicate video in batch: {video_id}")
        video_ids.append(video_id)
    if not video_ids:
        raise ValueError("No videos supplied")
    process = subprocess.run(
        ["node", str(Path(__file__).with_name("goodgoodtools_browser.cjs"))],
        input=json.dumps({"videos": video_ids, "submit": submit, "timeout": timeout,
                          "max_concurrency": max_concurrency}),
        text=True,
        capture_output=True,
        timeout=timeout + 30,
        check=False,
    )
    if process.returncode:
        raise RuntimeError(process.stderr.strip() or "GoodGoodTools browser process failed")
    outcomes = {}
    for item in json.loads(process.stdout):
        video_id = str(item["video_id"])
        if item["status"] == "ok":
            outcomes[video_id] = {"status": "ok",
                                  "result": _parse_result(video_id, item["task_url"], item["title"],
                                                          item["raw"], item["subtitle"])}
        else:
            outcomes[video_id] = {"status": item["status"], "error": item.get("error", "")}
    missing = [video_id for video_id in video_ids if video_id not in outcomes]
    if missing:
        raise RuntimeError(f"Browser adapter omitted videos: {missing}")
    return outcomes
