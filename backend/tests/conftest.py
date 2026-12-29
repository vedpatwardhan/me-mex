import importlib.util
import json
import logging
import os
import sys
from pathlib import Path

backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

_parallel_path = Path(__file__).resolve().parent / "_parallel_env.py"
_parallel_spec = importlib.util.spec_from_file_location("memex_parallel_env", _parallel_path)
assert _parallel_spec and _parallel_spec.loader
_parallel_mod = importlib.util.module_from_spec(_parallel_spec)
_parallel_spec.loader.exec_module(_parallel_mod)
configure_pytest_worker_runtime = _parallel_mod.configure_pytest_worker_runtime
xdist_worker_label = _parallel_mod.xdist_worker_label

configure_pytest_worker_runtime()

import app.db.store as store_module
import pytest

pytest_plugins = ["tests.pytest_llm_bypass_guard", "tests.pytest_timing_telemetry"]
from app.db.store import Store
from fastapi.testclient import TestClient
from main import app
from tests.support.llm_doubles import set_recorded_intradoc_for_tests, stub_agent_chains

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def bind_worker_session_checkpoint(monkeypatch):
    """LangGraph session JSON uses a store scoped to this xdist worker (not shared dev data)."""
    from app.agents.session import session_plane
    from app.config import settings
    from app.services.checkpoints import JsonCheckpointStore

    store = JsonCheckpointStore(settings.CHECKPOINTS_DIR)
    monkeypatch.setattr(session_plane, "_checkpoint", store)
    yield


def pytest_configure(config):
    os.environ["ME_MEX_PYTEST_WORKER"] = xdist_worker_label()


def pytest_xdist_auto_num_workers(config):
    """Cap workers when live Colab is enabled to reduce tunnel overload and 524 flakes."""
    try:
        from app.config import settings

        if settings.CHAT_LLM_MODE == "live":
            import os

            cpus = os.cpu_count() or 4
            return max(1, min(2, cpus // 2 or 1))
    except Exception:
        logging.getLogger(__name__).debug(
            "pytest_xdist_auto_num_workers live cap skipped", exc_info=True
        )
    return None


@pytest.fixture(autouse=True)
def reset_store_singleton():
    store_module._store = None
    yield
    store_module._store = None


@pytest.fixture(autouse=True)
def reset_job_runtime():
    """Keep the process-local job ledger isolated between tests."""
    from app.agents.jobs import job_runtime

    with job_runtime._registry_lock:
        job_runtime._jobs.clear()
        job_runtime._by_thread.clear()
        job_runtime._cancel_events.clear()
        job_runtime._resume_events.clear()
    yield
    with job_runtime._registry_lock:
        job_runtime._jobs.clear()
        job_runtime._by_thread.clear()
        job_runtime._cancel_events.clear()
        job_runtime._resume_events.clear()


@pytest.fixture(autouse=True)
def reset_test_llm_doubles():
    set_recorded_intradoc_for_tests(None)
    yield
    set_recorded_intradoc_for_tests(None)


@pytest.fixture(autouse=True)
def disable_proactive_completion_turns_in_tests(monkeypatch):
    """Proactive completion threads race pytest DB teardown; production-only feature."""
    monkeypatch.setattr(
        "app.agents.turn.completion_turn.schedule_completion_turn",
        lambda **_kwargs: None,
    )


@pytest.fixture
def stub_chains(monkeypatch):
    """Opt-in deterministic ``get_chains`` for unit tests (not for ``@pytest.mark.llm``)."""
    for target in (
        "app.llm.chains.get_chains",
        "app.llm.get_chains",
        "app.agents.workers.gist.get_chains",
        "app.agents.workers.intradoc.get_chains",
        "app.agents.workers._support.get_chains",
        "app.ingest.pipeline.get_chains",
    ):
        monkeypatch.setattr(target, stub_agent_chains)
    yield


@pytest.fixture
def mongo_db_name():
    return os.environ.get("DB_NAME", "test-me-mex")


@pytest.fixture
def store(mongo_db_name) -> Store:
    store = Store(db_name=mongo_db_name)
    for coll in (
        "nodes",
        "edges",
        "projects",
        "passages",
        "documents",
        "pending_approvals",
        "highlights",
        "reorg_proposals",
    ):
        store._db[coll].delete_many({})
    yield store
    store.close()


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def project(store):
    return store.create_project(name="Test Project")


@pytest.fixture
def dock_context_json(project):
    """Minimal ``context_json`` for dock ``POST /api/conversation/turn/stream`` tests."""
    return {
        "active_project_id": project.id,
        "project_id": project.id,
        "custom_fields": {},
    }


@pytest.fixture
def voice_context_json(dock_context_json):
    """Deprecated alias; use ``dock_context_json``."""
    return dock_context_json


@pytest.fixture
def empty_project(store):
    return store.create_project(name="Empty Project")


@pytest.fixture
def project_scoped(store):
    p = store.create_project(name="Scoped Project")
    from app.db import ToolContext
    from app.tools import project as project_tools

    ctx = ToolContext(project_id=p.id, thread_id="scope", store=store)
    project_tools.update_project_scope(
        ctx, introduction="Robotics: manipulation, sim-to-real, VLA policies."
    )
    return store.get_project(p.id)


@pytest.fixture
def robotics_seed_graph(store, project_scoped):
    """Small graph for W4/W5/W11."""
    from app.models import Edge, Node, NodeKind, new_id

    pid = project_scoped.id
    hub = Node(
        _id=new_id("hub"),
        title="Manipulation hub",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    store.upsert_node(hub)
    root = Node(
        _id=new_id("root"),
        title="ERA paper",
        description="gist",
        node_kind=NodeKind.ROOT,
        project_id=pid,
    )
    store.upsert_node(root)
    for i in range(9):
        n = Node(
            _id=new_id("leaf"),
            title=f"Leaf {i}",
            description="",
            node_kind=NodeKind.CONCEPT_M,
            project_id=pid,
        )
        store.upsert_node(n)
        store.add_edge(
            Edge(
                _id=new_id("edge"),
                source_id=hub.id,
                target_id=n.id,
                project_id=pid,
            )
        )
    return {"hub_id": hub.id, "root_id": root.id, "project_id": pid}


@pytest.fixture
def tmpdir_checkpoint(tmp_path, monkeypatch):
    cp_dir = tmp_path / "cp"
    cp_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CHECKPOINTS_DIR", str(cp_dir))
    return cp_dir


@pytest.fixture
def recorded_intra_doc_chunks():
    """Fixture JSON only — does not enable recorded intradoc mode (use live agents)."""
    path = FIXTURES / "intradoc" / "recorded_chunks.json"
    return json.loads(path.read_text())
