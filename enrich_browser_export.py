"""Enrich a complete signed-browser card export with pinned Douyin detail metadata."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys

from local_provider import UPSTREAM_REV


def enrich(cards_file: Path, upstream: Path, reuse_file: Path | None = None) -> dict:
    revision = subprocess.run(["git", "-C", str(upstream), "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()
    if revision != UPSTREAM_REV:
        raise ValueError("Unreviewed Douyin signing source")
    sys.path.insert(0, str(upstream.resolve() / "scripts"))
    import douyin_fetch

    manifest = json.loads(cards_file.read_text(encoding="utf-8"))
    uid, items = manifest.get("sec_uid"), manifest.get("items")
    if (not isinstance(uid, str) or not re.fullmatch(r"MS4wLjAB[\w-]+", uid)
            or manifest.get("source") != "signed Chrome profile grid + pinned Douyin detail API"
            or manifest.get("terminal", {}).get("has_more") is not False
            or not isinstance(items, list) or len(items) != manifest.get("displayed_total")):
        raise ValueError("Incomplete signed-browser card export")
    ids = set()
    for index, card in enumerate(items):
        video_id = card.get("id")
        if (card.get("index") != index or not isinstance(video_id, str)
                or not re.fullmatch(r"\d{15,}", video_id) or video_id in ids
                or card.get("kind") not in ("video", "note")):
            raise ValueError(f"Invalid or duplicate browser card at index {index}")
        ids.add(video_id)
    reused = {}
    if reuse_file is not None:
        from batch import validate_creator_export
        previous = json.loads(reuse_file.read_text(encoding="utf-8"))
        validate_creator_export(uid, previous)
        reused = {entry["id"]: entry for entry in previous["items"]}


    def detail(card: dict) -> dict:
        old = reused.get(card["id"])
        if old is not None and old["kind"] == card["kind"]:
            return {**card, "create_time": old["create_time"], "author_uid": uid}
        result = douyin_fetch.fetch_aweme_detail(card["id"])
        if str(result.get("aweme_id")) != card["id"] or result.get("author", {}).get("sec_uid") != uid:
            raise ValueError(f"Detail identity mismatch for card {card['index']}")
        created = result.get("create_time")
        if not isinstance(created, int) or created <= 0:
            raise ValueError(f"Detail lacks publication time for card {card['index']}")
        return {**card, "create_time": created, "author_uid": uid}

    with ThreadPoolExecutor(max_workers=3) as pool:
        manifest["items"] = list(pool.map(detail, items))
    from batch import validate_creator_export
    validate_creator_export(uid, manifest)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cards-json", required=True, type=Path)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--reuse-json", type=Path, help="Previously verified manifest for detail reuse")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"Refusing to overwrite existing export: {args.output}")
    result = enrich(args.cards_json, args.upstream, args.reuse_json)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(result['items'])} creator works: {args.output}")


if __name__ == "__main__":
    main()
