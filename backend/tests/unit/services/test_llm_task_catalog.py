import re
from pathlib import Path

from app.services.llm_task_catalog import known_caller_strings, lookup_task_spec


def test_known_production_callers_have_specs():
    chains = Path(__file__).resolve().parents[3] / "app" / "llm" / "chains.py"
    text = chains.read_text(encoding="utf-8")
    found = set(re.findall(r'caller="([^"]+)"', text))
    assert found
    missing = found - known_caller_strings()
    assert not missing, f"Add catalog entries for: {sorted(missing)}"


def test_reference_structure_and_reorg_partition_lookup():
    ref = lookup_task_spec("reference_structure")
    assert ref.task_id == "reference.structure"
    part = lookup_task_spec("reorg.partition.max_coverage")
    assert part.task_id == "reorg.partition"
