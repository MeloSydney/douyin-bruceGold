"""Shared, fail-closed subtitle contract and Markdown artifact writer."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import os
import re
import tempfile
from zoneinfo import ZoneInfo

VIDEO_ID = re.compile(r"(?:/video/|/share/video/|aweme_id=)(\d{15,})")
CANONICAL = "https://www.douyin.com/video/{}"
SHANGHAI = ZoneInfo("Asia/Shanghai")


def published_time(result: dict) -> datetime:
    value = result.get("published_at")
    if not isinstance(value, str):
        raise ValueError("Verified publish timestamp required")
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Invalid publish timestamp") from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None or not result.get("published_source"):
        raise ValueError("Timezone-aware publish timestamp and source required")
    return timestamp.astimezone(SHANGHAI)



def video_id_from_url(url: str) -> str:
    match = VIDEO_ID.search(url)
    if not match:
        raise ValueError("No resolved Douyin video ID; resolve short links before writing")
    return match.group(1)


def validate(result: dict, expected_id: str) -> dict:
    if str(result.get("video_id", "")) != expected_id:
        raise ValueError("Provider returned a different video ID")
    segments = result.get("segments")
    if not isinstance(segments, list) or not segments:
        raise ValueError("Missing timestamped transcript segments")
    duration = result.get("duration_ms")
    if duration is not None and (not isinstance(duration, int) or duration <= 0):
        raise ValueError("Invalid duration")
    previous = -1
    seen = set()
    for segment in segments:
        start, end, text = segment["start_ms"], segment["end_ms"], segment["text"]
        if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end <= start or start < previous:
            raise ValueError("Invalid or reversed segment timestamps")
        if duration is not None and end > duration + 1000:
            raise ValueError("Segment exceeds video duration")
        if not isinstance(text, str) or not text.strip() or (start, end, text) in seen:
            raise ValueError("Empty or duplicated segment")
        previous = end
        seen.add((start, end, text))
    if not isinstance(result.get("transcript"), str) or not result["transcript"].strip():
        raise ValueError("Missing raw transcript")
    published_time(result)
    return result


def stamp(ms: int) -> str:
    minutes, remainder = divmod(ms, 60000)
    return f"{minutes:02d}:{remainder / 1000:05.2f}"


def provider_label(result: dict) -> str:
    provider = str(result.get("provider") or "")
    if provider.startswith("goodgoodtools"):
        return "goodgoodtools (web subtitle extraction)"
    if provider.startswith("local"):
        model = result.get("model") or "faster-whisper small"
        return f"local ASR — lucky-Luor/bilibili-douyin-notes ({model}, CPU int8)"
    return provider


def save(result: dict, original_url: str, output: Path, *, overwrite: bool = False) -> Path:
    video_id = str(result["video_id"])
    validate(result, video_id)
    canonical = CANONICAL.format(video_id)
    source = result.get("source_url")
    if source and VIDEO_ID.search(source) and video_id_from_url(source) != video_id:
        raise ValueError("Source video URL does not match video ID")
    sources = output / "_tempfile"
    sources.mkdir(parents=True, exist_ok=True)
    target = sources / f"{published_time(result):%m%d_%Y%m%d_%H%M%S}_{video_id}_字幕.md"
    raw = sources / f"{target.stem}.raw.json"
    if target.exists() and not overwrite:
        existing = json.loads(raw.read_text(encoding="utf-8")) if raw.exists() else None
        if existing and existing.get("result") == result and existing.get("original_url") == original_url:
            return target
        raise FileExistsError(f"Existing subtitle differs; use --overwrite: {target}")
    result = {**result, "provider_label": provider_label(result)}
    meta = [("Video ID", video_id), ("URL", canonical),
            ("Title", result.get("title")), ("Author", result.get("author")),
            ("Published", result.get("published_at")), ("Published source", result.get("published_source")),
            ("Duration (ms)", result.get("duration_ms")), ("Provider", result["provider_label"]),
            ("Source result", result.get("source_url")), ("Capture time", result.get("captured_at") or datetime.now(timezone.utc).isoformat()),
            ("Cover OCR", result.get("cover_text")), ("Cover type (literal OCR)", result.get("cover_type")),
            ("Transcript status", result.get("transcript_status") or "unreviewed")]
    lines = ["# 抖音视频字幕", "", *[f"- {key}: {value if value is not None else ''}" for key, value in meta],
             "", "## 逐段字幕（原始识别）", ""]
    lines += [f"[{stamp(s['start_ms'])}-{stamp(s['end_ms'])}] {s['text']}" for s in result["segments"]]
    lines += ["", "## 原始转写", "", result["transcript"], ""]
    payload = json.dumps({"original_url": original_url, "result": result}, ensure_ascii=False, indent=2) + "\n"
    for path, content in ((raw, payload), (target, "\n".join(lines))):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=sources, delete=False) as file:
            file.write(content)
            temp = Path(file.name)
        os.replace(temp, path)
    return target

def find_existing_subtitle(video_id: str, published_at: str, output: Path) -> dict | None:
    """Reuse a verified existing subtitle pair before any provider/network work.

    Returns artifact info when BOTH the MD and raw.json exist and validate; returns
    None when neither exists (caller should generate); raises ValueError when the
    pair is partial, invalid, or mismatched (caller must fail closed, never overwrite).
    """
    expected = published_time({"published_at": published_at, "published_source": "existing artifact lookup"})
    sources = output / "_tempfile"
    target = sources / f"{expected:%m%d_%Y%m%d_%H%M%S}_{video_id}_字幕.md"
    raw = sources / f"{target.stem}.raw.json"
    if not target.exists() and not raw.exists():
        return None
    if not (target.exists() and raw.exists()):
        raise ValueError(f"existing subtitle pair incomplete (need both MD and raw.json): {target}")
    try:
        payload = json.loads(raw.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"existing raw.json is not valid JSON: {exc}") from exc
    result = payload.get("result")
    if not isinstance(result, dict):
        raise ValueError("existing raw.json lacks a result object")
    validate(result, video_id)
    if published_time(result) != expected:
        raise ValueError("existing artifact publish time does not match verified publish time")
    text = target.read_text(encoding="utf-8")
    if f"- Video ID: {video_id}" not in text or f"- URL: {CANONICAL.format(video_id)}" not in text:
        raise ValueError("existing MD metadata does not correspond to the raw result")
    for segment in result["segments"]:
        if f"[{stamp(segment['start_ms'])}-{stamp(segment['end_ms'])}] {segment['text']}" not in text:
            raise ValueError("existing MD is missing a segment present in the raw result")
    return {"file": str(target), "raw_file": str(raw), "provider": result.get("provider"),
            "provider_label": result.get("provider_label") or provider_label(result)}
