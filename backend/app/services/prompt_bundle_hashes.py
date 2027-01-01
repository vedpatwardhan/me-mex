"""Short content hashes for prompt templates (training export / slice by release)."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

from app.llm.schemas.workers import format_worker_route_intent_guide
from app.prompts import load_prompt
from app.services.llm_task_catalog import LLMTaskSpec

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


@lru_cache(maxsize=64)
def _hash_prompt_file(template_id: str) -> str | None:
    name = template_id if template_id.endswith(".md") else f"{template_id}.md"
    path = _PROMPTS_DIR / name
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def supervisor_rendered_prompt_hash() -> str:
    """Rendered Supervisor system prompt (worker_route + intent guide)."""
    guide = format_worker_route_intent_guide()
    rendered = load_prompt("worker_route", project_scope="", intent_guide=guide)
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()[:16]


def prompt_bundle_hashes_for_task(spec: LLMTaskSpec) -> dict[str, str]:
    out: dict[str, str] = {}
    for template_id in spec.prompt_template_ids:
        if template_id == "worker_route":
            out[template_id] = supervisor_rendered_prompt_hash()
        elif template_id == "reference_structure":
            h = _hash_prompt_file("reference_structure.md")
            if h:
                out[template_id] = h
        else:
            h = _hash_prompt_file(template_id)
            if h:
                out[template_id] = h
    return out
