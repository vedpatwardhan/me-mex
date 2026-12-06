from __future__ import annotations

import hashlib
import time

from app.db import ToolContext
from app.ingest import fetch_cache
from app.services.phase_timing import log_phase
from app.services.timing import timed_tool
from app.tools.search_tools import SearchTools


@timed_tool
def fetch_normalized_text(ctx: ToolContext, url: str) -> dict:
    """Return normalized text + content hash (no LLM)."""
    cached = fetch_cache.get_fetch(url)
    if cached is not None:
        log_phase("fetch", "cache_hit", 0.0, url=url[:120])
        return cached
    start = time.perf_counter()
    doc = SearchTools.fetch_document(url)
    text = doc.get("content", "") or ""
    normalized = text.strip()
    content_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    result = {
        "text": normalized,
        "content_hash": content_hash,
        "url": url,
        "status": doc.get("status", "SUCCESS" if normalized else "ERROR"),
        "error": doc.get("error"),
        "doc_type": doc.get("doc_type"),
    }
    fetch_cache.set_fetch(url, result)
    log_phase(
        "fetch",
        "download",
        (time.perf_counter() - start) * 1000,
        url=url[:120],
        content_hash=content_hash,
        char_count=len(normalized),
    )
    return result
