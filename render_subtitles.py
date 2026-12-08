"""Render verified subtitle MD/raw pairs from output/_tempfile as root-level HTML."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
import os
import tempfile
from pathlib import Path

from __common.render import CSS as SHARED_CSS, esc
from __common.stance import Stance, stance_html, validate as validate_stances
import re

from core import CANONICAL, find_existing_subtitle, provider_label, published_time, stamp, validate

SOURCES_DIR = "_tempfile"
COMBINED_SUFFIX = "_BruceGold_字幕汇总.html"
GLOSSARY = Path(__file__).with_name("glossary.user.json")



# Shared stance markup and stylesheet accompany source-specific subtitle cards.
# Analysis is supplied by the reviewed manifest, never inferred from transcription.
CSS = SHARED_CSS + """
:root { color-scheme: light; }
main.wrap { max-width: 900px; margin: 0 auto; padding: 28px 16px 64px; }
header.page h1 { overflow-wrap: anywhere; }
article.sub-card { border: 1px solid var(--line); border-radius: 10px; background: var(--panel);
  padding: 16px 18px; margin-bottom: 18px; }
article.sub-card h3 { margin: 0 0 4px; font-size: 17px; overflow-wrap: anywhere; }
article.sub-card .meta { color: var(--muted); font-size: 12.5px; margin: 0 0 10px; overflow-wrap: anywhere; }
article.sub-card .analysis { margin: 14px 0; line-height: 1.65; overflow-wrap: anywhere; }
article.sub-card .analysis h4 { margin: 10px 0 3px; }
article.sub-card .analysis p { margin: 4px 0; }
article.sub-card .market-stance { padding: 10px 12px; border-radius: 8px;
  background: var(--rawbg); border: 1px solid var(--line); }
details.transcript { margin-top: 12px; border: 1px solid var(--line); border-radius: 8px;
  background: var(--rawbg); }
details.transcript summary { cursor: pointer; padding: 8px 14px; font-size: 13.5px;
  color: var(--muted); user-select: none; }
details.transcript ol { list-style: none; margin: 0; padding: 4px 14px 14px; }
details.transcript li { display: grid; grid-template-columns: 145px minmax(0, 1fr); gap: 16px;
  border-top: 1px solid var(--line); padding: 8px 0; font-size: 14px; }
details.transcript time { color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
details.transcript .segment { white-space: pre-wrap; overflow-wrap: anywhere; }
@media (max-width: 540px) { details.transcript li { grid-template-columns: 1fr; gap: 2px; } }
"""


def sources_dir(output: Path) -> Path:
    return output / SOURCES_DIR

ANALYSIS_FILE = "analysis.json"
EVIDENCE_TIME = re.compile(r"\[(\d{2}):(\d{2})(?:-(\d{2}):(\d{2}))?\]")


def load_analysis(output: Path, video_ids: list[str], segments: dict[str, list[dict]]) -> dict[str, dict]:
    """Require one complete reviewed annotation for each source pair."""
    path = sources_dir(output) / ANALYSIS_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Analysis manifest must be a video-ID mapping: {path}")
    records = []
    for video_id, item in data.items():
        if not isinstance(item, dict) or set(item) != {"summary", "score", "scope", "timescale", "evidence"}:
            raise ValueError(f"Incomplete analysis for video {video_id}: {path}")
        summary = item["summary"]
        if not isinstance(summary, str) or not summary.strip() or any(ord(ch) < 32 and ch not in "\t\n" for ch in summary):
            raise ValueError(f"Invalid summary for video {video_id}: {path}")
        records.append(Stance(video_id, item["score"], item["scope"], item["timescale"], item["evidence"]))
    validate_stances(records, video_ids)
    for video_id, item in data.items():
        matches = list(EVIDENCE_TIME.finditer(item["evidence"]))
        if not matches:
            raise ValueError(f"Missing timestamped evidence for video {video_id}: {path}")
        intervals = [(s["start_ms"] // 1000, s["end_ms"] // 1000) for s in segments[video_id]]
        for match in matches:
            start = int(match[1]) * 60 + int(match[2])
            end = int(match[3]) * 60 + int(match[4]) if match[3] else start
            if end < start or not any(a <= start <= b for a, b in intervals) or not any(a <= end <= b for a, b in intervals):
                raise ValueError(f"Evidence timestamp outside transcript for video {video_id}: {match[0]}")
    return data


def _display_corrections(video_id: str) -> dict[str, str]:
    """Use verified, video-scoped glossary entries for display, not source rewrites."""
    if not GLOSSARY.exists():
        return {}
    entries = json.loads(GLOSSARY.read_text(encoding="utf-8"))["categories"]["通用"]
    return {wrong: entry["correct"] for wrong, entry in entries.items()
            if not entry.get("disabled") and video_id in entry.get("display_video_ids", [entry.get("source")])}


def _display_lines(text: str, corrections: dict[str, str] | None = None) -> str:
    """Render readable lines and scoped corrections without changing source or timestamps."""
    if corrections:
        pattern = re.compile("|".join(re.escape(word) for word in sorted(corrections, key=len, reverse=True)))
        text = pattern.sub(lambda match: corrections[match.group()], text)
    breaks = []
    for match in re.finditer(r"[，,。！？!?；;]|(?:首先|其次|随后|然后|但是|不过|所以|因此|而且|同时|另外|那么|因为|如果|其实|我们)", text):
        end = match.end() if match.group() in "，,。！？!?；;" else match.start()
        if end >= len(text) or end - (breaks[-1] if breaks else 0) < 22:
            continue
        if match.group() in "，," and end - (breaks[-1] if breaks else 0) < 38:
            continue
        breaks.append(end)
    return "<br>".join(esc(text[start:end]) for start, end in zip([0, *breaks], [*breaks, len(text)]))


def _card(markdown: Path, analysis: dict) -> str:
    """One escaped analysis and unreviewed machine transcript card."""
    raw = markdown.with_name(markdown.stem + ".raw.json")
    payload = json.loads(raw.read_text(encoding="utf-8"))
    result = payload["result"]
    video_id = str(result["video_id"])
    validate(result, video_id)
    lookup_root = markdown.parent.parent if markdown.parent.name == SOURCES_DIR else markdown.parent
    if find_existing_subtitle(video_id, result["published_at"], lookup_root) is None:
        raise ValueError(f"Subtitle source pair mismatch: {markdown}")
    url = CANONICAL.format(video_id)
    title = esc(str(result.get("title") or "抖音视频字幕"))
    published = esc(published_time(result).isoformat())
    provider = esc(str(result.get("provider_label") or provider_label(result)))
    status = esc(str(result.get("transcript_status") or "unreviewed"))
    corrections = _display_corrections(video_id)
    rows = "\n".join(
        f'<li><time>{stamp(s["start_ms"])}–{stamp(s["end_ms"])}</time>'
        f'<span class="segment">{_display_lines(s["text"], corrections)}</span></li>'
        for s in result["segments"])
    annotation = Stance(video_id, analysis["score"], analysis["scope"],
                        analysis["timescale"], analysis["evidence"])
    return (f'<article class="sub-card"><h3>{title}</h3>'
            f'<p class="meta">发布时间：{published} · <a href="{url}" rel="noopener noreferrer">{url}</a></p>'
            f'<p class="meta">来源：{provider} · 转写状态：{status}</p>'
            f'<section class="analysis"><h4>总结归纳</h4><p>{esc(analysis["summary"])}</p>'
            f'{stance_html(annotation, origin="AI分析未经人工复核")}</section>'
            f'<details class="transcript"><summary>查看字幕（完整时间轴；机器识别未经人工核对；词表校正仅用于展示，原始转写未改）</summary>'
            f"<ol>{rows}</ol></details></article>")


def subtitle_files(output: Path) -> list[Path]:
    """Every verified source pair lives in output/_tempfile; none may be omitted."""
    files = sorted(sources_dir(output).glob("*_字幕.md"))
    if not files:
        raise ValueError(f"No subtitle Markdown files found under {sources_dir(output)}")
    return files



def _atomic_write(target: Path, page: str) -> None:
    """Temp file + os.replace so an interrupted write never leaves a partial page."""
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         delete=False, prefix=f".{target.name}.") as file:
            file.write(page)
            temp = Path(file.name)
        os.replace(temp, target)
        temp = None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)

def render_combined(output: Path) -> Path:
    """Newest-first combined page; verify all pairs and annotations before publication."""
    files = subtitle_files(output)
    cards = []
    for markdown in files:
        payload = json.loads(markdown.with_name(markdown.stem + ".raw.json").read_text(encoding="utf-8"))
        result = payload["result"]
        video_id = str(result["video_id"])
        validate(result, video_id)
        cards.append((published_time(result), markdown, video_id, result["segments"]))
    analysis = load_analysis(output, [card[2] for card in cards], {card[2]: card[3] for card in cards})
    cards.sort(key=lambda card: card[0], reverse=True)
    rendered = "\n".join(_card(markdown, analysis[video_id]) for _, markdown, video_id, _ in cards)
    date = datetime.now(timezone.utc).astimezone()
    day = f"{date:%m%d}"
    target = output / f"{day}{COMBINED_SUFFIX}"
    page = (f'<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>BruceGold 字幕汇总 · {day}</title><style>{CSS}</style></head>"
            f'<body><div class="wrap"><header class="page"><h1>BruceGold 字幕汇总</h1>'
            f'<p class="src">生成时间：{esc(date.isoformat(timespec="seconds"))} · '
            f"来源目录：{esc(SOURCES_DIR)}/ · 共 {len(files)} 条已验证字幕，按发布时间降序。"
            f"源字幕为机器识别（unreviewed）；AI分析未经人工复核。</p></header>"
            f"{rendered}<footer class='page'>evidence: {esc(SOURCES_DIR)}/*.raw.json · {ANALYSIS_FILE}</footer>"
            f"</div></body></html>\n")
    _atomic_write(target, page)
    return target


def render_subtitle(markdown: Path, *, overwrite: bool = False) -> Path:
    """Standalone reviewed card for one verified _tempfile Markdown pair."""
    output = markdown.parent.parent if markdown.parent.name == SOURCES_DIR else markdown.parent
    raw = json.loads(markdown.with_name(markdown.stem + ".raw.json").read_text(encoding="utf-8"))
    result = raw["result"]
    video_id = str(result["video_id"])
    pairs = [json.loads(md.with_name(md.stem + ".raw.json").read_text(encoding="utf-8"))["result"]
             for md in subtitle_files(output)]
    analysis = load_analysis(output, [str(pair["video_id"]) for pair in pairs],
                             {str(pair["video_id"]): pair["segments"] for pair in pairs})
    target = output / f"{markdown.stem}.html"
    if target.exists() and not overwrite:
        raise FileExistsError(f"existing HTML differs from a fresh render; pass overwrite: {target}")
    page = (f'<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{esc(markdown.stem)}</title><style>{CSS}</style></head>"
            f'<body><div class="wrap">{_card(markdown, analysis[video_id])}</div></body></html>\n')
    _atomic_write(target, page)
    return target


def refresh(output: Path) -> Path:
    """Hook for core.save/batch: rebuild the combined page for an output root."""
    return render_combined(output)


def main() -> None:
    parser = argparse.ArgumentParser(description="Render subtitle Markdown/raw pairs to HTML")
    parser.add_argument("paths", nargs="+", type=Path,
                        help="An output root (combined page) or subtitle MD file(s) in _tempfile")
    parser.add_argument("--overwrite", action="store_true", help="Allow replacing an existing standalone HTML")
    args = parser.parse_args()
    for path in args.paths:
        if path.is_dir():
            print(render_combined(path))
        else:
            print(render_subtitle(path, overwrite=args.overwrite))


if __name__ == "__main__":
    main()
