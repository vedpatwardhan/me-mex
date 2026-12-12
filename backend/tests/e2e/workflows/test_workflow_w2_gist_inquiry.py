from tests.colab_markers import LLM

pytestmark = LLM


def test_gist_inquiry_no_root(client, store, project_scoped):
    r = client.post(
        "/api/agent/turn",
        json={
            "text": "What's the gist of this paper?",
            "thread_id": "w2",
            "context_json": {"active_project_id": project_scoped.id},
        },
    )
    assert r.status_code == 200
    roots = [n for n in store.list_nodes(project_scoped.id) if n.node_kind.value == "ROOT"]
    assert len(roots) == 0


def test_direct_gist_commit(client, store, project_scoped):
    r = client.post(
        "/api/agent/turn",
        json={
            "text": "create root",
            "thread_id": "w2b",
            "context_json": {
                "active_project_id": project_scoped.id,
                "custom_fields": {
                    "title": "ERA",
                    "gist": "Embodied rollout",
                    "force_gist_commit": True,
                },
            },
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["graph_write"] is True
    details = body.get("details") or {}
    assert (details.get("result") or {}).get("root_id") or details.get("gist_saved")
