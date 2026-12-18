#!/usr/bin/env python3
"""
discover_boards.py — Compounding Public ATS Board Prober (v3.0).

Fixes the v2.x `?content=true?content=true` URL duplication defect by using
idempotent URL normalization, and expands discovery across Greenhouse, Lever,
and AshbyHQ public boards.
"""
import json
from pathlib import Path
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

ROOT = Path(__file__).resolve().parent.parent
DYNAMIC_SOURCES_PATH = ROOT / "jobagent" / "state" / "dynamic_sources.json"


def build_greenhouse_board_url(slug: str, include_content: bool = True) -> str:
    """Idempotently construct a Greenhouse board API URL without duplicating ?content=true."""
    clean_slug = slug.strip().strip("/").split("?")[0]
    base = f"https://boards-api.greenhouse.io/v1/boards/{clean_slug}/jobs"
    parsed = urlparse(base)
    query = dict(parse_qsl(parsed.query))
    if include_content:
        query["content"] = "true"
    return urlunparse(parsed._replace(query=urlencode(query)))


def build_lever_board_url(slug: str) -> str:
    clean_slug = slug.strip().strip("/").split("?")[0]
    return f"https://api.lever.co/v0/postings/{clean_slug}?mode=json"


def build_ashby_board_url(slug: str) -> str:
    clean_slug = slug.strip().strip("/").split("?")[0]
    return f"https://api.ashbyhq.com/posting-api/job-board/{clean_slug}"


def sanitize_existing_sources(path=DYNAMIC_SOURCES_PATH):
    path = Path(path)
    if not path.exists():
        return {"fixed": 0, "total": 0}
    data = json.loads(path.read_text(encoding="utf-8"))
    fixed = 0
    for src in data.get("sources", []):
        url = src.get("url", "")
        if "?content=true?content=true" in url:
            src["url"] = url.replace("?content=true?content=true", "?content=true")
            fixed += 1
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return {"fixed": fixed, "total": len(data.get("sources", []))}


if __name__ == "__main__":
    print(json.dumps(sanitize_existing_sources(), indent=2))
