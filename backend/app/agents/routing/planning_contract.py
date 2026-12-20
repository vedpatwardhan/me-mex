"""Machine-generated Supervisor planning_contract (session/field facts only)."""

from __future__ import annotations

from typing import Any

from app.agents.routing.dispatch_context import dispatch_root_id


def enrich_planning_contract(
    *,
    planning_contract: dict[str, Any],
    hints: dict[str, Any],
    custom_fields: dict[str, Any],
    project_scope_status: str,
    routing_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Add JSON-shaped examples and protocol flags from binding hints and custom fields."""
    out = dict(planning_contract)
    url_rows = list(hints.get("url_field_rows") or [])
    link_ids = list(out.get("link_target_ids") or [])

    if url_rows and link_ids:
        field = str(url_rows[0].get("field") or "")
        ref = str(url_rows[0].get("reference") or "")
        if field and ref:
            out["example_dispatch_tasks"] = [
                {
                    "worker": "gist",
                    "intent": "source_summary",
                    "dispatch": True,
                    "source_field": field,
                    "source_reference": ref,
                    "reply": None,
                    "content": None,
                    "title": None,
                },
                {
                    "worker": "link",
                    "intent": "link",
                    "dispatch": True,
                    "defer": True,
                    "after_affinity_keys": ["gist"],
                    "source_field": field,
                    "source_reference": ref,
                    "target_ids": link_ids[:5],
                    "root_id": None,
                    "reply": None,
                },
            ]

    if len(url_rows) >= 3:
        tasks: list[dict[str, Any]] = []
        for index, row in enumerate(url_rows[:3]):
            field = str(row.get("field") or "")
            ref = str(row.get("reference") or "")
            if not field or not ref:
                continue
            if index < 2:
                tasks.append(
                    {
                        "worker": "gist",
                        "intent": "source_summary",
                        "dispatch": True,
                        "source_field": field,
                        "source_reference": ref,
                        "reply": None,
                    }
                )
            else:
                tasks.append(
                    {
                        "worker": "intradoc",
                        "intent": "source_analysis",
                        "dispatch": True,
                        "source_field": field,
                        "source_reference": ref,
                        "reply": None,
                    }
                )
        if len(tasks) == 3:
            out["example_three_paper_dispatch_tasks"] = tasks

    raw = str(custom_fields.get("raw_text") or "").strip()
    root_id = dispatch_root_id(routing_context or {"custom_fields": custom_fields})
    if raw and root_id:
        out["intradoc_staging_protocol"] = {
            "worker": "intradoc",
            "intent": "source_analysis",
            "dispatch": True,
            "root_id": str(root_id),
            "source_field": None,
            "source_reference": None,
            "reply": None,
            "uses_custom_field": "raw_text",
        }

    singular = list(hints.get("singular_active_jobs") or [])
    if singular:
        out["job_control_target_id_required"] = True
        out["singular_active_job_ids"] = singular

    if project_scope_status == "unset":
        out["scope_onboarding_required"] = True

    query_node = custom_fields.get("query_node_id")
    if query_node:
        out["retrieval_protocol"] = {
            "worker": "retrieval",
            "intent": "retrieval",
            "dispatch": True,
            "target_id": str(query_node),
            "reply": None,
        }

    return out


def apply_intradoc_staging_protocol(
    decision: Any,
    routing_context: dict[str, Any],
) -> Any:
    """Align intradoc staging routes with ``raw_text`` and a selected paper ROOT."""
    from app.llm.schemas import WorkerRoute

    if not isinstance(decision, WorkerRoute):
        return decision
    fields = routing_context.get("custom_fields") or {}
    raw = str(fields.get("raw_text") or "").strip()
    root_id = dispatch_root_id(routing_context)
    if not raw or not root_id:
        return decision
    if decision.worker != "intradoc" or decision.intent != "source_analysis":
        return decision
    return decision.model_copy(
        update={
            "root_id": str(root_id),
            "source_field": None,
            "source_reference": None,
        }
    )
