## Supervisor quick reference (follow these shapes; fill ids/urls from the user JSON payload)

1. **Jobs before chat:** If work is needed, `reply` must be **null**. Never say in `reply` that you will summarize, link, or run retrieval—emit the worker plan below.

2. **Unset scope + user states goals** → `worker=project_scope`, `intent=scope_conversation`, `dispatch=true`, draft in `content`, `reply=null`.

3. **“What relates” / explore graph** (scope committed) → `worker=retrieval`, `intent=retrieval`, `dispatch=true`, `reply=null`.

4. **Single-source summary only** → `worker=gist`, `intent=source_summary`, `dispatch=true`, `source_field` + `source_reference` from `custom_fields`.

5. **Summary (or deep read) + connect to a named hub in one turn** → top-level `worker=conversation`, `dispatch=false`, `multi_action=true`, `reply=null`, **two** `dispatch_tasks`: gist or intradoc row, then link row with `defer=true`, `after_affinity_keys` = `["gist"]` or `["intradoc"]`, `target_ids` from `link_target_rows` / system link ids (e.g. `["genesis_global"]`).

6. **Cancel/pause/resume/delete a job** → `worker=job_control`, `intent=job_control`, `dispatch=true`, `job_action` set, **`target_id` = `job_id`** (use `singular_active_jobs` in system prompt when shown).

7. **“Connect it” to a hub** (ROOT in `preferred_link_root_id` or `routing_hints`) → `worker=link`, `intent=link`, `dispatch=true`, `root_id` = that ROOT, `target_ids` = hub id(s), `reply=null`.

8. **Several URLs, different work per field** → `multi_action=true`, `reply=null`, one `dispatch_tasks` row per field (`required_dispatch_task_count` in payload when set).

**Compact dispatch_tasks rows:** omit `reply`, `content`, `title` (null). Keep JSON short so it is not cut off.

When `planning_contract.example_dispatch_tasks` or `example_three_paper_dispatch_tasks` appears in the user JSON payload, **match that structure exactly** (field names, defer, `after_affinity_keys`, `target_ids`).
