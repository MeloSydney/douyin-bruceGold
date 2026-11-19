"""Pinned upstream Douyin download and local faster-whisper transcription."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen

from core import CANONICAL, video_id_from_url

UPSTREAM_REV = "59fadaae2eea040bfeb578c541e27782115cb1fb"
SHORT = re.compile(r"https?://v\.douyin\.com/[\w-]+")
LINE = re.compile(r"^\[(\d+):(\d{2})\]\s*(.+)$")


def resolve(url: str) -> tuple[str, str]:
    match = SHORT.search(url)
    if match:
        request = Request(match.group(), headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(request, timeout=30) as response:
            url = response.url
    return video_id_from_url(url), url


def run(*args: str, timeout: int = 1800) -> dict:
    proc = subprocess.run(args, text=True, capture_output=True, timeout=timeout, check=False)
    if proc.returncode:
        raise RuntimeError(f"{' '.join(args[:2])} failed ({proc.returncode}): {proc.stderr[-3000:]} {proc.stdout[-1000:]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        pass
    for line in reversed(proc.stdout.splitlines()):
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    raise RuntimeError(f"Upstream produced no JSON receipt: {proc.stderr[-1000:]}")


def fetch_local(url: str, *, upstream: Path, python: str = sys.executable,
                work_dir: Path | None = None) -> tuple[dict, Path]:
    upstream = upstream.resolve()
    rev = subprocess.run(["git", "-C", str(upstream), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    if rev != UPSTREAM_REV:
        raise RuntimeError(f"Unreviewed upstream revision {rev}; expected {UPSTREAM_REV}")
    video_id, resolved = resolve(url)
    root = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="douyin-subtitle-"))
    root.mkdir(parents=True, exist_ok=True)
    scripts = upstream / "scripts"
    run(python, str(scripts / "doctor.py"), "--platform", "douyin", "--json", timeout=180)
    receipt = run(python, str(scripts / "douyin_fetch.py"), resolved, str(root))
    if str(receipt.get("video_id")) != video_id:
        raise ValueError("Downloaded metadata video ID mismatch")
    meta = json.loads((root / "metadata.json").read_text(encoding="utf-8"))
    if str(meta.get("video_id")) != video_id or meta.get("platform") != "douyin":
        raise ValueError("Downloaded metadata identity mismatch")
    media = root / "media_p01.mp4"
    if not media.is_file() or media.stat().st_size < 100 * 1024:
        raise ValueError("Downloaded media is absent or incomplete")
    transcript_receipt = run(python, str(scripts / "bili_transcribe.py"), str(root / "metadata.json"), "--page", "1", "--lang", "zh")
    if transcript_receipt.get("status") != "ok":
        raise ValueError(f"ASR did not produce a completed transcript: {transcript_receipt}")
    transcript_path = Path(transcript_receipt["file"])
    if not transcript_path.resolve().is_relative_to(root.resolve()):
        raise ValueError("ASR output escaped work directory")
    transcript = transcript_path.read_text(encoding="utf-8").strip()
    starts = []
    for line in transcript.splitlines():
        match = LINE.match(line)
        if not match:
            raise ValueError(f"Invalid ASR timestamped line: {line[:100]}")
        starts.append((int(match[1]) * 60000 + int(match[2]) * 1000, match[3].strip()))
    # Pinned douyin_fetch.py writes duration as rounded seconds; no duration_ms field.
    duration_ms = int(meta.get("duration", 0) * 1000)
    if not duration_ms:
        raise ValueError("Missing video duration")
    segments = [{"start_ms": start, "end_ms": starts[i + 1][0] if i + 1 < len(starts) else duration_ms,
                 "text": text} for i, (start, text) in enumerate(starts)]
    result = {"video_id": video_id, "title": meta.get("title"), "author": meta.get("owner"),
              "published_at": None, "published_source": None,
              "duration_ms": duration_ms, "provider": "local/faster-whisper", "source_url": CANONICAL.format(video_id),
              "transcript": transcript, "segments": segments, "transcript_status": "unreviewed ASR; end times inferred from next start / video duration (upstream timestamps have 1s precision)",
              "model": transcript_receipt.get("model_used"), "fallback_reasons": transcript_receipt.get("fallback_reasons", [])}
    return result, root
