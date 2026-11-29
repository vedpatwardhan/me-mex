"""Shared helpers for e2e HTTP agent turns."""


def root_id_from_turn_response(body: dict) -> str:
    details = body.get("details") or {}
    result = details.get("result") or {}
    if isinstance(result, dict) and result.get("root_id"):
        return str(result["root_id"])
    raise AssertionError(f"Expected root_id in turn response, got: {body!r}")
