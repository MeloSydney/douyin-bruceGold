"""Single-video subtitle CLI; local ASR by default."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from core import save, validate
from local_provider import fetch_local, resolve
from datetime import datetime
from zoneinfo import ZoneInfo
from local_provider import UPSTREAM_REV


DETAIL_SCRIPT = '''import json,sys
sys.path.insert(0,sys.argv[1])
import douyin_fetch
detail=douyin_fetch.fetch_aweme_detail(sys.argv[2])
print(json.dumps({"video_id":detail.get("aweme_id"),"create_time":detail.get("create_time"),"title":detail.get("desc") or detail.get("item_title"),"author":detail.get("author",{}).get("nickname")},ensure_ascii=False))'''


def fetch_publish_detail(video_id: str, *, upstream: Path, python: str) -> dict:
    revision = subprocess.run(["git", "-C", str(upstream), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    if revision != UPSTREAM_REV:
        raise ValueError(f"Unreviewed Douyin detail source revision: {revision}")
    process = subprocess.run([python, "-c", DETAIL_SCRIPT, str(upstream.resolve() / "scripts"), video_id],
                             capture_output=True, text=True, timeout=120, check=False)
    if process.returncode:
        raise RuntimeError(f"Douyin detail request failed: {process.stderr[-700:]}")
    try:
        detail = json.loads(process.stdout.splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise ValueError("Douyin detail did not return metadata") from exc
    if str(detail.get("video_id")) != video_id or not isinstance(detail.get("create_time"), int) or detail["create_time"] <= 0:
        raise ValueError("Douyin detail has missing or mismatched ID/publish time")
    return detail



def subtitle(url: str, *, output: Path, provider: str = "local", upstream: Path | None = None,
             python: str = sys.executable, submit: bool | None = None, read_only: bool = False,
             overwrite: bool = False, published_at: str | None = None) -> dict:
    video_id, canonical_input = resolve(url)
    if published_at is None:
        if upstream is None:
            raise ValueError("--upstream pinned checkout required to verify publish time")
        detail = fetch_publish_detail(video_id, upstream=upstream, python=python)
        published_at = datetime.fromtimestamp(detail["create_time"], ZoneInfo("Asia/Shanghai")).isoformat()
    else:
        detail = None
    attempts = []
    auto = provider == "auto"
    options = ["goodgoodtools", "local"] if auto else [provider]
    if submit is None:
        submit = provider == "goodgoodtools" and not read_only
    for option in options:
        started = time.monotonic()
        work = None
        try:
            if option == "goodgoodtools":
                from goodgoodtools_provider import fetch_goodgoodtools
                # Legacy auto probes completed results only; explicit web provider submits unless read-only.
                result = fetch_goodgoodtools(canonical_input, submit=False if auto else submit)
            else:
                if upstream is None:
                    raise ValueError("--upstream pinned checkout required for local provider")
                work = Path(tempfile.mkdtemp(prefix="douyin-subtitle-"))
                result, work = fetch_local(canonical_input, upstream=upstream, python=python, work_dir=work)
            result["published_at"] = published_at
            result["published_source"] = "verified creator post-list create_time" if detail is None else "Douyin detail create_time"
            if detail is not None:
                result["title"] = detail["title"] or result.get("title")
                result["author"] = detail["author"] or result.get("author")
            validate(result, video_id)
            target = save(result, url, output, overwrite=overwrite)
            attempts.append({"provider": option, "status": "ok", "seconds": round(time.monotonic() - started, 2)})
            if work is not None:
                shutil.rmtree(work)  # Only this invocation's media; user-supplied work dirs are never used.
            return {"video_id": video_id, "file": str(target), "attempts": attempts}
        except Exception as exc:
            attempts.append({"provider": option, "status": "error", "seconds": round(time.monotonic() - started, 2), "error": str(exc),
                             "diagnostics_dir": str(work) if work else None})
            if not auto:
                break
    if auto:
        attempts.append({"provider": "goodgoodtools", "status": "advisory",
                         "error": "No completed GoodGoodTools result and local ASR failed."})
    raise RuntimeError(json.dumps({"video_id": video_id, "attempts": attempts}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract Douyin video subtitle segments")
    parser.add_argument("url")
    parser.add_argument("--provider", choices=("goodgoodtools", "local", "auto"), default="local")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--upstream", type=Path, help="Reviewed upstream checkout at pinned revision")
    parser.add_argument("--python", default=sys.executable, help="Isolated upstream Python interpreter")
    parser.add_argument("--read-only", action="store_true",
                        help="Do not submit to GoodGoodTools; reuse only completed results")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(subtitle(args.url, provider=args.provider, output=args.output, upstream=args.upstream,
                                  python=args.python, read_only=args.read_only, overwrite=args.overwrite), ensure_ascii=False))
    except Exception as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
