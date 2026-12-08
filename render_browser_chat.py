#!/usr/bin/env python3
"""Render an authenticated, browser-captured BruceGold group-chat JSON export."""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import os
import re
from pathlib import Path
import tempfile
from datetime import date, timedelta

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "output"
GROUP = "布鲁斯知识分享月群u"
SENDER = "布鲁斯的金融宝藏"
MIME = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}

# Count textual mentions by message block, not repeated words or image contents.
METRICS = (
    ("TRIN_额", re.compile(r"(?<![A-Za-z])TRIN[_＿ ]*额", re.I)),
    ("TRIN_量", re.compile(r"(?<![A-Za-z])TRIN[_＿ ]*量", re.I)),
    ("TRIN（未区分）", re.compile(r"(?<![A-Za-z])TRIN(?![_＿ ]*[额量A-Za-z])", re.I)),
    ("宽广度", re.compile(r"宽广[度都]")),
    ("PCR", re.compile(r"(?<![A-Za-z])PCR(?![A-Za-z])", re.I)),
    ("成交额", re.compile(r"成交额")),
    ("量能/缩放量", re.compile(r"量能|缩量|放量")),
    ("额价差", re.compile(r"额价差")),
    ("IV", re.compile(r"(?<![A-Za-z])IV(?![A-Za-z])", re.I)),
    ("OI", re.compile(r"(?<![A-Za-z])OI(?![A-Za-z])", re.I)),
    ("VIX", re.compile(r"(?<![A-Za-z])VIX(?![A-Za-z])", re.I)),
    ("RSI", re.compile(r"(?<![A-Za-z])RSI(?![A-Za-z])", re.I)),
    ("涨跌家数", re.compile(r"涨\d+[/／]跌\d+|涨家占比|上涨家数|下跌家数")),
    ("涨跌停", re.compile(r"涨停|跌停")),
    ("融资占比", re.compile(r"融资占比")),
)


def image_extension(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    raise ValueError("Unsupported or invalid chat image")


def _collect(payload: dict) -> tuple[list, dict[str, bytes], list[str]]:
    if payload.get("group") != GROUP or payload.get("sender") != SENDER or payload.get("complete") is not True:
        raise ValueError("Wrong group/sender or incomplete history boundary")
    days = payload.get("days")
    if not isinstance(days, list) or len(days) != 3 or any(not isinstance(day, str) for day in days):
        raise ValueError("Exactly three calendar days required")
    parsed = [date.fromisoformat(day) for day in days]
    if parsed != sorted(set(parsed)) or any(b - a != timedelta(days=1) for a, b in zip(parsed, parsed[1:])):
        raise ValueError("Days must be three consecutive chronological dates")
    messages = payload.get("messages")
    if not isinstance(messages, list):
        raise ValueError("Missing messages")
    ids: set[str] = set()
    indexed = []
    assets: dict[str, bytes] = {}
    for message in messages:
        if not isinstance(message, dict) or message.get("sender") != SENDER or message.get("day") not in days:
            raise ValueError("Message outside target sender/day")
        ident, order = message.get("id"), message.get("order")
        if not isinstance(ident, str) or not ident or ident in ids or not isinstance(order, int) or isinstance(order, bool):
            raise ValueError("Missing/duplicate message ID or invalid chronological order")
        ids.add(ident)
        text, label = message.get("text"), message.get("time_label")
        if not isinstance(text, str) or not isinstance(label, str):
            raise ValueError("Invalid text/time label")
        grouped_with_older = message.get("grouped_with_older", False)
        if type(grouped_with_older) is not bool:
            raise ValueError("Invalid grouped_with_older flag")
        image_paths = []
        images = message.get("images", [])
        if not isinstance(images, list):
            raise ValueError("Invalid images")
        for image in images:
            if not isinstance(image, dict) or image.get("mime") not in MIME or not isinstance(image.get("base64"), str):
                raise ValueError("Image must contain captured bytes and MIME")
            try:
                data = base64.b64decode(image["base64"], validate=True)
            except (ValueError, base64.binascii.Error) as exc:
                raise ValueError("Invalid image base64") from exc
            ext = image_extension(data)
            filename = hashlib.sha256(data).hexdigest() + ext
            assets[filename] = data
            image_paths.append(filename)
        indexed.append({"day": message["day"], "order": order, "id": ident, "text": text,
                        "label": label, "images": image_paths, "grouped_with_older": grouped_with_older})
    indexed.sort(key=lambda item: (days.index(item["day"]), item["order"], item["id"]))
    last_day = last_label = last_time = None
    for item in indexed:
        if item["day"] != last_day:
            last_day, last_label, last_time = item["day"], None, None
        label = item["label"]
        match = re.search(r"(?<!\d)(?:[01]\d|2[0-3]):[0-5]\d(?!\d)", label)
        if label:
            last_label = label
            item["display"] = label
            last_time = match.group() if match else None
        elif last_label:
            item["display"] = f"接续此前消息 · {last_label}（非精确时间）"
        else:
            item["display"] = f"{item['day']}（页面未单独标时）"
        item["time"] = match.group() if match else (last_time if not label else None)
    indexed.reverse()
    return indexed, assets, days


def _group(indexed: list) -> list[list]:
    groups: list[list] = []
    for item in indexed:
        if (groups and groups[-1][-1]["day"] == item["day"]
                and (groups[-1][-1]["grouped_with_older"]
                     or (item["time"] is not None and groups[-1][0]["time"] == item["time"]))):
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups


def _block(group: list) -> dict:
    ids = [item["id"] for item in group]
    fingerprint = [(item["id"], item["text"], item["time"], item["label"],
                    item["grouped_with_older"], item["images"]) for item in group]
    digest = hashlib.sha256(json.dumps(fingerprint, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:16]
    time = group[-1]["time"] if any(item["grouped_with_older"] for item in group[:-1]) else group[0]["time"]
    return {"block_id": f"{group[0]['day']}:{digest}", "day": group[0]["day"],
            "time": time, "message_ids": ids, "texts": [item["text"] for item in group]}


def build_blocks(payload: dict) -> list[dict]:
    """Return newest-first grouping metadata for independent manual scoring."""
    indexed, _, _ = _collect(payload)
    return [_block(group) for group in _group(indexed)]


def metric_summary(groups: list[list], blocks: list[dict], days: list[str]) -> str:
    rows = []
    for name, pattern in METRICS:
        matches = [block for group, block in zip(groups, blocks)
                   if pattern.search("\n".join(item["text"] for item in group))]
        if matches:
            counts = [sum(block["day"] == day for block in matches) for day in reversed(days)]
            links = "、".join(f'<a href="#{html.escape(block["block_id"], quote=True)}">'
                             f'{html.escape(block["day"][5:])} {html.escape(block["time"] or "未标时")}</a>'
                             for block in matches)
            rows.append((len(matches), name, counts, links))
    rows.sort(key=lambda row: (-row[0], row[1]))
    heading = "".join(f"<th>{html.escape(day)}</th>" for day in reversed(days))
    body = "".join(f"<tr><th>{html.escape(name)}</th><td>{total}</td>"
                   + "".join(f"<td>{count}</td>" for count in counts)
                   + f"<td>{links}</td></tr>" for total, name, counts, links in rows)
    return ('<section class="metrics"><h2>量化指标使用概览</h2>'
            '<p>仅统计群主文字中提及的指标；每个指标在同一消息块内计一次。图片未做 OCR，提及次数不等于指标实际参与决策的次数。</p>'
            f'<table><thead><tr><th>指标</th><th>三日合计</th>{heading}<th>原文位置</th></tr></thead>'
            f'<tbody>{body}</tbody></table></section>')


def prepare(payload: dict, scores: dict) -> tuple[str, dict[str, bytes]]:
    indexed, assets, days = _collect(payload)
    groups = _group(indexed)
    blocks = [_block(group) for group in groups]
    entries = scores.get("blocks") if isinstance(scores, dict) else None
    if not isinstance(entries, dict) or set(entries) != {block["block_id"] for block in blocks}:
        raise ValueError("Stale or incomplete score manifest block coverage")
    for entry in entries.values():
        if (not isinstance(entry, dict) or type(entry.get("score")) is not int
                or entry["score"] not in (-2, -1, 0, 1, 2)
                or not isinstance(entry.get("evidence"), str) or not entry["evidence"].strip()):
            raise ValueError("Score manifest requires reviewed integer score and nonempty evidence")
    sections = []
    for day in reversed(days):
        cards = []
        for group, block in zip(groups, blocks):
            if block["day"] != day:
                continue
            entry = entries[block["block_id"]]
            score = entry["score"]
            tone = "positive" if score > 0 else "negative" if score < 0 else "neutral"
            parts = []
            for item in group:
                body = f'<p>{html.escape(item["text"])}</p>' if item["text"] else ""
                pictures = "".join(f'<img loading="lazy" src="_tempfile/chat_images/{name}" alt="群聊图片">' for name in item["images"])
                parts.append(f'<div class="message" data-message-id="{html.escape(item["id"], quote=True)}">'
                             f'{body}{pictures}</div>')
            time_label = block["time"] or (group[-1]["display"] if any(
                item["grouped_with_older"] for item in group[:-1]) else group[0]["display"])
            cards.append(f'<article id="{html.escape(block["block_id"], quote=True)}" class="message_block {tone}" data-block-id="{html.escape(block["block_id"], quote=True)}">'
                         f'<div class="review">评分 {score:+d} · {html.escape(entry["evidence"])}</div>'
                         f'<div class="block-time">{html.escape(time_label)}</div>'
                         f'<div class="block-id">块 ID：<code>{html.escape(block["block_id"])}</code></div>'
                         + "".join(parts) + '</article>')
        sections.append(f'<section><h2>{html.escape(day)}</h2>{"".join(cards) or "<p>当日无目标发送者消息</p>"}</section>')
    title = "BruceGold 群聊 · " + GROUP
    document = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<title>{html.escape(title)}</title><style>'
                'body{font:16px/1.6 system-ui,sans-serif;background:#f5f6f8;color:#20242a;margin:auto;max-width:850px;padding:20px}'
                'section{margin:28px 0}.message_block{background:white;border:1px solid #ddd;border-radius:9px;padding:14px;margin:10px 0;overflow-wrap:anywhere}'
                '.message_block.positive{background:#fff0f0}.message_block.negative{background:#eff9f0}'
                '.message+.message{border-top:1px solid #ddd;margin-top:12px;padding-top:12px}'
                '.review{font-weight:600;margin-bottom:10px}.block-time{color:#666;font-size:13px}.block-id{color:#666;font-size:13px;margin-bottom:10px}'
                '.message p{white-space:pre-wrap}.message img{display:block;max-width:100%;height:auto;margin:12px 0}'
                '.metrics{overflow-x:auto}.metrics table{border-collapse:collapse;width:100%;font-size:14px}'
                '.metrics th,.metrics td{border:1px solid #ddd;padding:6px 8px;text-align:left;vertical-align:top}'
                '.metrics th{white-space:nowrap}.metrics a{white-space:nowrap;margin-right:4px}'
                '</style></head><body>' + f'<h1>{html.escape(title)}</h1>'
                + metric_summary(groups, blocks, days) + ''.join(sections) + '</body></html>')
    return document, assets


def publish(source: Path) -> Path:
    # Preflight before reading input, writing files, or requesting anything.
    legacy = ROOT / "bruceGold"
    if (not OUTPUT.is_symlink() or not OUTPUT.is_dir() or not legacy.is_symlink()
            or not legacy.is_dir() or OUTPUT.resolve() != legacy.resolve()):
        raise ValueError(f"Missing, broken, or diverging BruceGold output symlinks: {OUTPUT}, {legacy}")
    payload = json.loads(source.read_text(encoding="utf-8"))
    stamp = date.fromisoformat(payload["days"][-1]).strftime("%m%d")
    manifest = source.with_name(f"{stamp}_BruceGold_群聊评分.json")
    scores = json.loads(manifest.read_text(encoding="utf-8"))
    document, assets = prepare(payload, scores)
    asset_dir = OUTPUT / "_tempfile" / "chat_images"
    asset_dir.mkdir(parents=True, exist_ok=True)
    for name, data in assets.items():
        target = asset_dir / name
        if target.exists():
            if target.read_bytes() != data:
                raise ValueError(f"Image hash mismatch: {target}")
            continue
        with tempfile.NamedTemporaryFile(dir=asset_dir, delete=False) as temporary:
            try:
                temporary.write(data)
                temporary.flush()
                os.fsync(temporary.fileno())
                staged = Path(temporary.name)
            except BaseException:
                Path(temporary.name).unlink(missing_ok=True)
                raise
        os.replace(staged, target)
    stamp = date.fromisoformat(payload["days"][-1]).strftime("%m%d")
    target = OUTPUT / f"{stamp}_BruceGold_群聊.html"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=OUTPUT, delete=False) as temporary:
        try:
            temporary.write(document)
            temporary.flush()
            os.fsync(temporary.fileno())
            staged = Path(temporary.name)
        except BaseException:
            Path(temporary.name).unlink(missing_ok=True)
            raise
    os.replace(staged, target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path, help="JSON captured by browser_chat_export.js")
    print(publish(parser.parse_args().export))
